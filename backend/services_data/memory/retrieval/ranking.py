from __future__ import annotations

from typing import Any


def reciprocal_rank_fusion(
    vector_results: list[dict[str, Any]],
    keyword_results: list[dict[str, Any]],
    *,
    rrf_k: int = 60,
    vector_weight: float = 1.0,
    keyword_weight: float = 1.0,
) -> list[dict[str, Any]]:
    """Merge ranked result lists without mixing incomparable raw scores."""
    merged: dict[str, dict[str, Any]] = {}

    for source_name, rows, weight in (
        ("vector", vector_results, vector_weight),
        ("keyword", keyword_results, keyword_weight),
    ):
        for rank, row in enumerate(rows, start=1):
            memory_id = str(row["id"])
            item = merged.setdefault(memory_id, dict(row))
            item["rrf_score"] = item.get("rrf_score", 0.0) + (
                weight / (rrf_k + rank)
            )
            item[f"{source_name}_rank"] = rank
            for key, value in row.items():
                if key not in item or item[key] is None:
                    item[key] = value

    return sorted(
        merged.values(),
        key=lambda item: (
            item.get("rrf_score", 0.0),
            item.get("importance", 0.0),
            item.get("created_at") or "",
        ),
        reverse=True,
    )
