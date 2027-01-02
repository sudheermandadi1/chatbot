from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import MemorySummaryLink


async def link_memories_to_summary(
    db: AsyncSession,
    memory_ids: list,
    memory_embeddings: list[list[float]],
    summary_embedding: list[float],
    summary_id,
):

    if not memory_ids:
        return 0

    if len(memory_ids) != len(memory_embeddings):
        raise ValueError("Memory IDs and embeddings count do not match.")

    existing_ids = set(
        (
            await db.scalars(
                select(MemorySummaryLink.memory_id).where(
                    MemorySummaryLink.summary_id == summary_id,
                    MemorySummaryLink.memory_id.in_(memory_ids),
                )
            )
        ).all()
    )

    links = []

    for memory_id, memory_embedding in zip(
        memory_ids,
        memory_embeddings,
    ):

        if memory_id in existing_ids:
            continue

        similarity = sum(
            a * b
            for a, b in zip(memory_embedding, summary_embedding)
        ) / (
            sum(a * a for a in memory_embedding) ** 0.5
            * sum(b * b for b in summary_embedding) ** 0.5
        )

        similarity = max(0.0, min(1.0, similarity))

        links.append(
            MemorySummaryLink(
                memory_id=memory_id,
                summary_id=summary_id,
                relevance=similarity,
            )
        )

    if links:
        db.add_all(links)
        await db.flush()

    return len(links)