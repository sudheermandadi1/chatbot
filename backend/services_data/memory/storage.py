from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import UserMemory


async def store_memories(
    db: AsyncSession,
    user_id,
    organization_id,
    conversation_id,
    memories: list[dict],
    embeddings: list[list[float]],
):
    if len(memories) != len(embeddings):
        raise ValueError("Memory and embedding counts do not match.")

    memory_ids = []
    new_memories = []

    for memory, embedding in zip(memories, embeddings):

        existing_id = await db.scalar(
            select(UserMemory.id).where(
                UserMemory.user_id == user_id,
                UserMemory.organization_id == organization_id,
                UserMemory.content == memory["content"],
            )
        )

        if existing_id is not None:
            memory_ids.append(existing_id)
            continue

        new_memory = UserMemory(
            user_id=user_id,
            organization_id=organization_id,
            source_conversation_id=conversation_id,
            memory_type=memory["memory_type"],
            content=memory["content"],
            embedding=embedding,
            importance=memory["importance"],
        )

        db.add(new_memory)
        new_memories.append(new_memory)

    await db.flush()

    for memory in new_memories:
        memory_ids.append(memory.id)

    return memory_ids