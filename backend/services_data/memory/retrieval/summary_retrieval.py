from __future__ import annotations

from collections import defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import ConversationSummary, MemorySummaryLink, UserMemory


async def retrieve_linked_summaries(
    db: AsyncSession,
    *,
    user_id: UUID,
    organization_id: UUID,
    memory_ids: list[UUID],
    limit: int = 5,
) -> list[dict[str, Any]]:
    if not memory_ids:
        return []

    # Both sides of the relationship are tenant-scoped. The model's summary
    # and memory IDs supplied by an LLM are never trusted on their own.
    statement = (
        select(
            ConversationSummary,
            func.count(func.distinct(MemorySummaryLink.memory_id)).label("matched_count"),
            func.max(MemorySummaryLink.relevance).label("max_link_relevance"),
            func.avg(MemorySummaryLink.relevance).label("avg_link_relevance"),
        )
        .join(
            MemorySummaryLink,
            MemorySummaryLink.summary_id == ConversationSummary.id,
        )
        .join(UserMemory, UserMemory.id == MemorySummaryLink.memory_id)
        .where(
            MemorySummaryLink.memory_id.in_(memory_ids),
            UserMemory.user_id == user_id,
            UserMemory.organization_id == organization_id,
            ConversationSummary.user_id == user_id,
            ConversationSummary.organization_id == organization_id,
        )
        .group_by(ConversationSummary.id)
        .order_by(
            func.count(func.distinct(MemorySummaryLink.memory_id)).desc(),
            func.max(MemorySummaryLink.relevance).desc(),
            ConversationSummary.updated_at.desc(),
        )
        .limit(max(1, min(limit, 30)))
    )

    rows = (await db.execute(statement)).all()
    results = []
    for summary, matched_count, max_relevance, avg_relevance in rows:
        results.append({
            "id": str(summary.id),
            "title": summary.title,
            "summary": summary.summary,
            "summary_type": summary.summary_type,
            "source_conversation_id": (
                str(summary.source_conversation_id)
                if summary.source_conversation_id else None
            ),
            "created_at": summary.created_at.isoformat() if summary.created_at else None,
            "updated_at": summary.updated_at.isoformat() if summary.updated_at else None,
            "matched_memory_count": int(matched_count or 0),
            "max_link_relevance": float(max_relevance or 0.0),
            "avg_link_relevance": float(avg_relevance or 0.0),
        })
    return results
