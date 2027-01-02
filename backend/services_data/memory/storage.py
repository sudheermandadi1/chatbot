from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import UserMemory

SIMILARITY_THRESHOLD = 0.90


async def store_memories(
    db: AsyncSession,
    user_id,
    organization_id,
    conversation_id,
    memories: list[dict],
    embeddings: list[list[float]],
):

    if len(memories) != len(embeddings):
        raise ValueError(
            "Memory and embedding counts do not match."
        )

    memory_ids = [None] * len(memories)

    for index, (memory, embedding) in enumerate(
        zip(memories, embeddings)
    ):

        distance = UserMemory.embedding.cosine_distance(
            embedding
        )

        result = await db.execute(
            select(
                UserMemory.id,
                distance.label("distance"),
            )
            .where(
                UserMemory.user_id == user_id,
                UserMemory.organization_id == organization_id,
            )
            .order_by(distance.asc())
            .limit(1)
        )

        existing = result.first()

        if (
            existing is not None
            and 1 - existing.distance >= SIMILARITY_THRESHOLD
        ):

            memory_ids[index] = existing.id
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

        await db.flush()

        memory_ids[index] = new_memory.id

    return memory_ids