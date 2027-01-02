
import asyncio
import logging
import selectors

from datetime import timedelta

from sqlalchemy import select, func

from backend.database import engine, sessionmaker

from backend.models import (
    AppUser,
    Conversation,
    MemoryProcessingJob,
    Message,
    utc_now,
)

from backend.services_data.memory.embeddings import (
    generate_embeddings,
)

from backend.services_data.memory.extractor import (
    extract_memories,
)

from backend.services_data.memory.link_storage import (
    link_memories_to_summary,
)

from backend.services_data.memory.schedular import (
    schedule_memory_extraction,
)

from backend.services_data.memory.storage import (
    store_memories,
)

from backend.services_data.memory.summary_extractor import (
    extract_conversation_summary,
)

from backend.services_data.memory.summary_storage import (
    store_conversation_summary,
)


logger = logging.getLogger(__name__)


MAX_ATTEMPTS = 3

POLL_INTERVAL = 5

INACTIVITY_MINUTES = 30

INACTIVITY_SCAN_INTERVAL = 60


# ------------------------------------------------
# STEP 1: Claim a pending memory job
# ------------------------------------------------

async def claim_pending_job():

    async with sessionmaker() as db:

        async with db.begin():

            job = await db.scalar(
                select(MemoryProcessingJob)
                .where(
                    MemoryProcessingJob.status == "pending"
                )
                .order_by(
                    MemoryProcessingJob.created_at.asc()
                )
                .limit(1)
                .with_for_update(skip_locked=True)
            )

            if job is None:
                return None

            job.status = "processing"
            job.attempts += 1

            return job.id


# ------------------------------------------------
# STEP 2: Process memory extraction job
# ------------------------------------------------

async def process_memory_job(job_id):

    try:

        # --------------------------------------------
        # Retrieve job and conversation messages
        # --------------------------------------------

        async with sessionmaker() as db:

            job = await db.get(
                MemoryProcessingJob,
                job_id,
            )

            if job is None or job.status != "processing":
                return

            user_id = job.user_id
            conversation_id = job.conversation_id

            start_id = job.start_message_id
            end_id = job.end_message_id

            organization_id = await db.scalar(
                select(AppUser.organization_id).where(
                    AppUser.id == user_id
                )
            )

            if organization_id is None:
                raise ValueError(
                    "User organization not found."
                )

            messages = (
                await db.scalars(
                    select(Message)
                    .where(
                        Message.conversation_id == conversation_id,
                        Message.id >= start_id,
                        Message.id <= end_id,
                    )
                    .order_by(Message.id.asc())
                )
            ).all()

            processed_message_count = len(messages)

            conversation_data = [
                {
                    "role": message.role,
                    "content": message.content,
                }
                for message in messages
                if message.role in {"user", "assistant"}
            ]

        if not conversation_data:
            raise ValueError(
                "No valid conversation messages found."
            )

        # --------------------------------------------
        # Extract memories
        # --------------------------------------------

        memories = await extract_memories(
            conversation_data
        )

        if memories is None:
            memories = []

        if not isinstance(memories, list):
            raise ValueError(
                "Memory extraction must return a list."
            )

        # --------------------------------------------
        # Extract multiple summaries with memory indices
        # --------------------------------------------

        summary_data = await extract_conversation_summary(
            conversation_data,
            memories,
        )

        if summary_data is None:
            summary_data = []

        if not isinstance(summary_data, list):
            raise ValueError(
                "Summary extraction must return a list."
            )

        logger.info(
            "SUMMARY EXTRACTION | Job: %s | Summaries: %s",
            job_id,
            len(summary_data),
        )

        # --------------------------------------------
        # Validate summary-memory associations
        # --------------------------------------------

        for summary_item in summary_data:

            if not isinstance(summary_item, dict):
                raise ValueError(
                    "Invalid summary item."
                )

            for field in ("title", "summary", "summary_type"):

                if (
                    not isinstance(summary_item.get(field), str)
                    or not summary_item[field].strip()
                ):
                    raise ValueError(
                        f"Invalid summary field: {field}"
                    )

            memory_indices = summary_item.get(
                "memory_indices"
            )

            if not isinstance(memory_indices, list):
                raise ValueError(
                    "memory_indices must be a list."
                )

            for index in memory_indices:

                if (
                    not isinstance(index, int)
                    or isinstance(index, bool)
                    or index < 0
                    or index >= len(memories)
                ):
                    raise ValueError(
                        f"Invalid memory index: {index}"
                    )

        # --------------------------------------------
        # Generate memory embeddings
        # --------------------------------------------

        if memories:

            memory_embeddings = await generate_embeddings(
                [
                    memory["content"]
                    for memory in memories
                ]
            )

            if len(memory_embeddings) != len(memories):
                raise ValueError(
                    "Memory and embedding counts do not match."
                )

        else:
            memory_embeddings = []

        # --------------------------------------------
        # Generate summary embeddings
        # --------------------------------------------

        if summary_data:

            summary_embeddings = await generate_embeddings(
                [
                    f"{summary['title']}\n{summary['summary']}"
                    for summary in summary_data
                ]
            )

            if len(summary_embeddings) != len(summary_data):
                raise ValueError(
                    "Summary and embedding counts do not match."
                )

        else:
            summary_embeddings = []

        # --------------------------------------------
        # Persist memories, summaries and relationships
        # --------------------------------------------

        async with sessionmaker() as db:

            async with db.begin():

                job = await db.get(
                    MemoryProcessingJob,
                    job_id,
                )

                if job is None or job.status != "processing":
                    return

                # ------------------------------------
                # Store memories
                # ------------------------------------

                memory_ids = await store_memories(
                    db=db,
                    user_id=user_id,
                    organization_id=organization_id,
                    conversation_id=conversation_id,
                    memories=memories,
                    embeddings=memory_embeddings,
                )

                if len(memory_ids) != len(memories):
                    raise ValueError(
                        "Memory and stored memory ID counts do not match."
                    )

                # ------------------------------------
                # Store summaries and link memories
                # ------------------------------------

                stored_summary_count = 0
                total_linked_count = 0

                for index, summary_item in enumerate(summary_data):

                    summary = await store_conversation_summary(
                        db=db,
                        user_id=user_id,
                        organization_id=organization_id,
                        conversation_id=conversation_id,
                        summary_data=summary_item,
                        embedding=summary_embeddings[index],
                    )

                    if summary is None:
                        continue

                    stored_summary_count += 1

                    # Select memories belonging to this summary

                    memory_indices = summary_item["memory_indices"]

                    related_memory_ids = [
                        memory_ids[i]
                        for i in dict.fromkeys(memory_indices)
                    ]

                    # Link relevant memories to summary

                    if related_memory_ids:

                        linked_count = await link_memories_to_summary(
                                db=db,
                                memory_ids=related_memory_ids,
                                memory_embeddings=[
                                    memory_embeddings[i]
                                    for i in dict.fromkeys(memory_indices)
                                ],
                                summary_embedding=summary_embeddings[index],
                                summary_id=summary.id,
                            )

                        total_linked_count += linked_count

                # ------------------------------------
                # Mark job completed
                # ------------------------------------

                job.status = "completed"

                job.processed_message_count = (
                    processed_message_count
                )

                job.completed_at = utc_now()
                job.last_error = None

            logger.info(
                "Memory job %s completed. "
                "Memories: %s, Summaries: %s, Links: %s",
                job_id,
                len(memory_ids),
                stored_summary_count,
                total_linked_count,
            )

        # --------------------------------------------
        # Schedule next complete batch
        # --------------------------------------------

        async with sessionmaker() as db:

            await schedule_memory_extraction(
                db=db,
                conversation_id=conversation_id,
                user_id=user_id,
            )

    except Exception as exc:

        logger.exception(
            "Memory processing failed for job %s",
            job_id,
        )

        async with sessionmaker() as db:

            async with db.begin():

                job = await db.get(
                    MemoryProcessingJob,
                    job_id,
                )

                if job and job.status == "processing":

                    job.last_error = str(exc)[:4000]

                    if job.attempts < MAX_ATTEMPTS:
                        job.status = "pending"
                    else:
                        job.status = "failed"

# ------------------------------------------------
# STEP 3: Detect inactive conversations
# ------------------------------------------------

async def schedule_inactive_conversations():

    cutoff = utc_now() - timedelta(
        minutes=INACTIVITY_MINUTES
    )

    async with sessionmaker() as db:

        result = await db.execute(
            select(
                Conversation.id,
                Conversation.owner_user_id,
            )
            .join(
                Message,
                Message.conversation_id == Conversation.id,
            )
            .where(
                Conversation.owner_user_id.is_not(None)
            )
            .group_by(
                Conversation.id,
                Conversation.owner_user_id,
            )
            .having(
                func.max(Message.created_at) <= cutoff
            )
        )

        conversations = result.all()

    if not conversations:
        return

    logger.info(
        "Inactive conversations detected: %s",
        len(conversations),
    )

    for conversation_id, user_id in conversations:

        try:

            async with sessionmaker() as db:

                job_id = await schedule_memory_extraction(
                    db=db,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    force=True,
                    inactive_before=cutoff,
                )

                if job_id:

                    logger.info(
                        "INACTIVE CONVERSATION | "
                        "Conversation: %s | Job: %s",
                        conversation_id,
                        job_id,
                    )

        except Exception:

            logger.exception(
                "Failed to schedule inactive conversation: %s",
                conversation_id,
            )


# ------------------------------------------------
# STEP 4: Main memory worker
# ------------------------------------------------

async def run_worker():

    logger.info("Memory worker started.")

    last_inactivity_scan = 0.0

    try:

        while True:

            current_time = (
                asyncio.get_running_loop().time()
            )

            if (
                current_time - last_inactivity_scan
                >= INACTIVITY_SCAN_INTERVAL
            ):

                try:

                    await schedule_inactive_conversations()

                except Exception:

                    logger.exception(
                        "Inactive conversation scan failed."
                    )

                last_inactivity_scan = current_time

            job_id = await claim_pending_job()

            if job_id is None:

                await asyncio.sleep(POLL_INTERVAL)

                continue

            await process_memory_job(job_id)

    finally:

        await engine.dispose()


# ------------------------------------------------
# STEP 5: Worker entry point
# ------------------------------------------------

if __name__ == "__main__":

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    asyncio.run(
        run_worker(),
        loop_factory=lambda: asyncio.SelectorEventLoop(
            selectors.SelectSelector()
        ),
    )
