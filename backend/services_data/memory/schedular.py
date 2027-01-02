from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import (
    Conversation,
    MemoryProcessingJob,
    Message,
)


BATCH_SIZE = 10


async def schedule_memory_extraction(
    db: AsyncSession,
    conversation_id,
    user_id,
    *,
    force: bool = False,
    inactive_before: datetime | None = None,
):
  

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

    if force:
        if inactive_before is None:
            raise ValueError(
                "inactive_before is required when force=True."
            )

        last_activity = await db.scalar(
            select(func.max(Message.created_at)).where(
                Message.conversation_id == conversation_id,
            )
        )

        if last_activity is None or last_activity > inactive_before:
            return None

    active_job_id = await db.scalar(
        select(MemoryProcessingJob.id)
        .where(
            MemoryProcessingJob.conversation_id == conversation_id,
            MemoryProcessingJob.status.in_(["pending", "processing"]),
        )
        .limit(1)
    )

    if active_job_id is not None:
        return active_job_id

    last_processed_id = await db.scalar(
        select(func.max(MemoryProcessingJob.end_message_id)).where(
            MemoryProcessingJob.conversation_id == conversation_id,
            MemoryProcessingJob.status == "completed",
        )
    )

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

    if not messages:
        return None

    if not force and len(messages) < BATCH_SIZE:
        return None

    start_message_id = messages[0].id
    end_message_id = messages[-1].id

    # The database has a unique constraint on this exact batch.
    # A failed batch must not be silently recreated on every inactivity scan.
    existing_batch_id = await db.scalar(
        select(MemoryProcessingJob.id).where(
            MemoryProcessingJob.conversation_id == conversation_id,
            MemoryProcessingJob.start_message_id == start_message_id,
            MemoryProcessingJob.end_message_id == end_message_id,
        )
    )

    if existing_batch_id is not None:
        return existing_batch_id

    job = MemoryProcessingJob(
        user_id=user_id,
        conversation_id=conversation_id,
        start_message_id=start_message_id,
        end_message_id=end_message_id,
        status="pending",
        processed_message_count=0,
        extraction_version=1,
    )

    db.add(job)
    await db.commit()
    await db.refresh(job)

    return job.id
