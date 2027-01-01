from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import (
    Conversation,
    Message,
    MemoryProcessingJob,
)

BATCH_SIZE = 10


async def schedule_memory_extraction(
    db: AsyncSession,
    conversation_id,
    user_id,
):

    # Lock the conversation to avoid concurrent job creation.
    conversation = await db.scalar(
        select(Conversation)
        .where(
            Conversation.id == conversation_id,
            Conversation.owner_user_id == user_id,
        )
        .with_for_update()
    )

    if conversation is None:
        return None

    # Don't create another job while one is being processed.
    active_job = await db.scalar(
        select(MemoryProcessingJob.id).where(
            MemoryProcessingJob.conversation_id == conversation_id,
            MemoryProcessingJob.status.in_(
                ["pending", "processing"]
            ),
        )
    )

    if active_job:
        return active_job

    # Find the last successfully processed message.
    last_processed_id = await db.scalar(
        select(
            func.max(MemoryProcessingJob.end_message_id)
        ).where(
            MemoryProcessingJob.conversation_id == conversation_id,
            MemoryProcessingJob.status == "completed",
        )
    )

    # Retrieve the next batch of messages.
    messages = (
        await db.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.id > (last_processed_id or 0),
            )
            .order_by(Message.id.asc())
            .limit(BATCH_SIZE)
        )
    ).all()

    if len(messages) < BATCH_SIZE:
        return None

    existing_batch = await db.scalar(
    select(MemoryProcessingJob.id).where(
        MemoryProcessingJob.conversation_id == conversation_id,
        MemoryProcessingJob.start_message_id == messages[0].id,
        MemoryProcessingJob.end_message_id == messages[-1].id,
    )
)

    if existing_batch:
        return existing_batch

    job = MemoryProcessingJob(
        user_id=user_id,
        conversation_id=conversation_id,
        start_message_id=messages[0].id,
        end_message_id=messages[-1].id,
        status="pending",
        processed_message_count=0,
        extraction_version=1,
    )

    db.add(job)

    await db.commit()
    await db.refresh(job)

    return job.id