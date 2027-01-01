from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.services_data.memory.retrieval.config import DEFAULT_CONFIG, RetrievalConfig
from backend.services_data.memory.retrieval.hybrid_retrieval import hybrid_memory_search
from backend.services_data.memory.retrieval.summary_retrieval import retrieve_linked_summaries
from backend.services_data.memory.retrieval.context_builder import build_memory_context


def build_retrieval_query(history: list[dict], max_messages: int = 6) -> str:
    selected = history[-max_messages:]
    return "\n".join(
        f"{item.get('role', 'user')}: {str(item.get('content', ''))[:2500]}"
        for item in selected
        if item.get("role") in {"user", "assistant"} and item.get("content")
    )


async def retrieve_initial_context(
    db: AsyncSession,
    *,
    user_id: UUID,
    organization_id: UUID,
    history: list[dict],
    config: RetrievalConfig = DEFAULT_CONFIG,
) -> tuple[list[dict], list[dict], str]:
    query = build_retrieval_query(history)
    memories = await hybrid_memory_search(
        db,
        user_id=user_id,
        organization_id=organization_id,
        query=query,
        limit=config.initial_memory_limit,
        config=config,
    )
    memory_ids = [UUID(item["id"]) for item in memories]
    summaries = await retrieve_linked_summaries(
        db,
        user_id=user_id,
        organization_id=organization_id,
        memory_ids=memory_ids,
        limit=config.initial_summary_limit,
    )
    context = build_memory_context(memories, summaries)
    return memories, summaries, context
