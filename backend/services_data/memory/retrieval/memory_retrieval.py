from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import UserMemory


def _memory_to_dict(memory: UserMemory, **extra: Any) -> dict[str, Any]:
    result = {
        "id": str(memory.id),
        "memory_type": memory.memory_type,
        "content": memory.content,
        "importance": float(memory.importance or 0.0),
        "source_conversation_id": (
            str(memory.source_conversation_id)
            if memory.source_conversation_id else None
        ),
        "created_at": memory.created_at.isoformat() if memory.created_at else None,
        "updated_at": memory.updated_at.isoformat() if memory.updated_at else None,
    }
    result.update(extra)
    return result


async def vector_memory_search(
    db: AsyncSession,
    *,
    user_id: UUID,
    organization_id: UUID,
    query_embedding: list[float],
    limit: int = 20,
) -> list[dict[str, Any]]:
    if len(query_embedding) != 1536:
        raise ValueError(
            f"Expected a 1536-dimensional embedding; received {len(query_embedding)}."
        )

    distance = UserMemory.embedding.cosine_distance(query_embedding).label("distance")
    statement = (
        select(UserMemory, distance)
        .where(
            UserMemory.user_id == user_id,
            UserMemory.organization_id == organization_id,
            UserMemory.embedding.is_not(None),
        )
        .order_by(distance.asc())
        .limit(max(1, min(limit, 100)))
    )

    rows = (await db.execute(statement)).all()
    results = []
    for memory, raw_distance in rows:
        distance_value = float(raw_distance)
        similarity = max(-1.0, min(1.0, 1.0 - distance_value))
        results.append(_memory_to_dict(memory, vector_similarity=similarity))
    return results


async def keyword_memory_search(
    db: AsyncSession,
    *,
    user_id: UUID,
    organization_id: UUID,
    query: str,
    limit: int = 20,
) -> list[dict[str, Any]]:
    query = query.strip()
    if not query:
        return []

    document = func.to_tsvector("simple", UserMemory.content)
    parsed_query = func.plainto_tsquery("simple", query)
    rank = func.ts_rank_cd(document, parsed_query).label("keyword_score")

    statement = (
        select(UserMemory, rank)
        .where(
            UserMemory.user_id == user_id,
            UserMemory.organization_id == organization_id,
            document.op("@@")(parsed_query),
        )
        .order_by(rank.desc(), UserMemory.importance.desc())
        .limit(max(1, min(limit, 100)))
    )

    rows = (await db.execute(statement)).all()
    return [
        _memory_to_dict(memory, keyword_score=float(score))
        for memory, score in rows
    ]


async def get_memories_by_ids(
    db: AsyncSession,
    *,
    user_id: UUID,
    organization_id: UUID,
    memory_ids: list[UUID],
) -> list[dict[str, Any]]:
    if not memory_ids:
        return []
    statement = select(UserMemory).where(
        UserMemory.id.in_(memory_ids),
        UserMemory.user_id == user_id,
        UserMemory.organization_id == organization_id,
    )
    rows = (await db.scalars(statement)).all()
    by_id = {str(row.id): _memory_to_dict(row) for row in rows}
    return [by_id[str(memory_id)] for memory_id in memory_ids if str(memory_id) in by_id]
