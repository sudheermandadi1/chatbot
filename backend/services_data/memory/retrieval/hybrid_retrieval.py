from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.services_data.memory.embeddings import generate_embeddings
from backend.services_data.memory.retrieval.config import DEFAULT_CONFIG, RetrievalConfig
from backend.services_data.memory.retrieval.memory_retrieval import (
    keyword_memory_search,
    vector_memory_search,
)
from backend.services_data.memory.retrieval.ranking import reciprocal_rank_fusion


async def hybrid_memory_search(
    db: AsyncSession,
    *,
    user_id: UUID,
    organization_id: UUID,
    query: str,
    limit: int = 10,
    config: RetrievalConfig = DEFAULT_CONFIG,
) -> list[dict]:
    query = query.strip()
    if not query:
        return []

    embeddings = await generate_embeddings([query])
    if not embeddings:
        return []

    # Keep operations sequential on one AsyncSession. AsyncSession is not
    # designed for concurrent use by multiple tasks.
    vector_results = await vector_memory_search(
        db,
        user_id=user_id,
        organization_id=organization_id,
        query_embedding=embeddings[0],
        limit=config.vector_candidates,
    )
    keyword_results = await keyword_memory_search(
        db,
        user_id=user_id,
        organization_id=organization_id,
        query=query,
        limit=config.keyword_candidates,
    )

    ranked = reciprocal_rank_fusion(
        vector_results,
        keyword_results,
        rrf_k=config.rrf_k,
        vector_weight=config.vector_weight,
        keyword_weight=config.keyword_weight,
    )

    # A vector-only result below the minimum similarity is removed. Keyword
    # matches remain eligible because exact lexical evidence can be useful.
    filtered = []
    for item in ranked:
        similarity = item.get("vector_similarity")
        has_keyword_match = item.get("keyword_rank") is not None
        if similarity is not None and similarity < config.min_vector_similarity and not has_keyword_match:
            continue
        filtered.append(item)

    return filtered[: max(1, min(limit, 50))]
