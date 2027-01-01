import asyncio
import logging
import selectors

from sqlalchemy import select

from backend.database import engine, sessionmaker
from backend.models import (
    AppUser,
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


async def claim_pending_job():
    async with sessionmaker() as db:
        async with db.begin():
            job = await db.scalar(
                select(MemoryProcessingJob)
                .where(MemoryProcessingJob.status == "pending")
                .order_by(MemoryProcessingJob.created_at.asc())
                .limit(1)
                .with_for_update(skip_locked=True)
            )

            if job is None:
                return None

            job.status = "processing"
            job.attempts += 1
            return job.id


async def process_memory_job(job_id):
    try:
        # ------------------------------------------------
        # STEP 1: Retrieve job and conversation messages
        # ------------------------------------------------
        async with sessionmaker() as db:
            job = await db.get(MemoryProcessingJob, job_id)

            if job is None or job.status != "processing":
                return

            user_id = job.user_id
            conversation_id = job.conversation_id
            start_id = job.start_message_id
            end_id = job.end_message_id
            processed_message_count = 0

            organization_id = await db.scalar(
                select(AppUser.organization_id).where(AppUser.id == user_id)
            )

            if organization_id is None:
                raise ValueError("User organization not found.")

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

        # Database session is closed here so no connection is held during LLM calls.

        # ------------------------------------------------
        # STEP 2: Extract memories and summary
        # ------------------------------------------------
        memories = await extract_memories(conversation_data)
        summary_data = await extract_conversation_summary(conversation_data)
        logger.info(
        "SUMMARY EXTRACTION | Job: %s | Result: %s",
        job_id,
        summary_data,
    )

        # ------------------------------------------------
        # STEP 3: Generate embeddings
        # ------------------------------------------------
        if memories:
            embeddings = await generate_embeddings(
                [memory["content"] for memory in memories]
            )
        else:
            embeddings = []

        # ------------------------------------------------
        # STEP 4: Persist memories, summary, links, and completion
        # ------------------------------------------------
        async with sessionmaker() as db:
            async with db.begin():
                job = await db.get(MemoryProcessingJob, job_id)

                if job is None or job.status != "processing":
                    return

                memory_ids = await store_memories(
                    db=db,
                    user_id=user_id,
                    organization_id=organization_id,
                    conversation_id=conversation_id,
                    memories=memories,
                    embeddings=embeddings,
                )

                summary = await store_conversation_summary(
                    db=db,
                    user_id=user_id,
                    organization_id=organization_id,
                    conversation_id=conversation_id,
                    summary_data=summary_data,
                )

                linked_count = 0
                if summary and memory_ids:
                    linked_count = await link_memories_to_summary(
                        db=db,
                        memory_ids=memory_ids,
                        summary_id=summary.id,
                    )

                job.status = "completed"
                job.processed_message_count = processed_message_count
                job.completed_at = utc_now()
                job.last_error = None

            logger.info(
                "Memory job %s completed. Memories: %s, Summary: %s, Links: %s",
                job_id,
                len(memory_ids),
                summary is not None,
                linked_count,
            )

        # ------------------------------------------------
        # STEP 5: Schedule the next batch if available
        # ------------------------------------------------
        async with sessionmaker() as db:
            async with db.begin():
                await schedule_memory_extraction(
                    db=db,
                    conversation_id=conversation_id,
                    user_id=user_id,
                )

    except Exception as exc:
        logger.exception("Memory processing failed for job %s", job_id)

        async with sessionmaker() as db:
            async with db.begin():
                job = await db.get(MemoryProcessingJob, job_id)

                if job and job.status == "processing":
                    job.last_error = str(exc)[:4000]
                    if job.attempts < MAX_ATTEMPTS:
                        job.status = "pending"
                    else:
                        job.status = "failed"


async def run_worker():
    logger.info("Memory worker started.")

    try:
        while True:
            job_id = await claim_pending_job()

            if job_id is None:
                await asyncio.sleep(POLL_INTERVAL)
                continue

            await process_memory_job(job_id)

    finally:
        await engine.dispose()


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