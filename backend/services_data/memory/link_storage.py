from backend.models import MemorySummaryLink


async def link_memories_to_summary(
    db,
    memory_ids,
    summary_id,
):

    links = []

    for memory_id in memory_ids:

        links.append(
            MemorySummaryLink(
                memory_id=memory_id,
                summary_id=summary_id,
                relevance=1.0,
            )
        )

    if links:
        db.add_all(links)

        await db.flush()

    return len(links)