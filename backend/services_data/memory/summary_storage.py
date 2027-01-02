from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import ConversationSummary


SUMMARY_SIMILARITY_THRESHOLD = 0.92


async def store_conversation_summary(
    db: AsyncSession,
    user_id,
    organization_id,
    conversation_id,
    summary_data: dict,
    embedding: list[float],
):

    if not summary_data:
        return None

    distance = ConversationSummary.embedding.cosine_distance(
        embedding
    )

    result = await db.execute(
        select(
            ConversationSummary.id,
            distance.label("distance"),
        )
        .where(
            ConversationSummary.user_id == user_id,
            ConversationSummary.organization_id == organization_id,
            ConversationSummary.summary_type == summary_data["summary_type"],
            ConversationSummary.embedding.is_not(None),
        )
        .order_by(distance.asc())
        .limit(1)
    )

    existing = result.first()

    if (
        existing is not None
        and 1 - existing.distance >= SUMMARY_SIMILARITY_THRESHOLD
    ):

        return await db.get(
            ConversationSummary,
            existing.id,
        )

    summary = ConversationSummary(
        user_id=user_id,
        organization_id=organization_id,
        source_conversation_id=conversation_id,
        title=summary_data["title"],
        summary=summary_data["summary"],
        summary_type=summary_data["summary_type"],
        embedding=embedding,
    )

    db.add(summary)

    await db.flush()

    return summary