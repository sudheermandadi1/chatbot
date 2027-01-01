from __future__ import annotations

import json
from typing import Any


def build_memory_context(
    memories: list[dict[str, Any]],
    summaries: list[dict[str, Any]],
    *,
    max_chars: int = 18000,
) -> str:
    """Create bounded, clearly labelled historical context for the LLM."""
    payload = {
        "memories": memories,
        "conversation_summaries": summaries,
    }
    serialized = json.dumps(payload, ensure_ascii=False, default=str, indent=2)
    if len(serialized) <= max_chars:
        return serialized

    # Preserve memories first, then include as many summaries as fit.
    compact = {"memories": memories, "conversation_summaries": []}
    for summary in summaries:
        candidate = {**compact, "conversation_summaries": compact["conversation_summaries"] + [summary]}
        if len(json.dumps(candidate, ensure_ascii=False, default=str)) > max_chars:
            break
        compact["conversation_summaries"].append(summary)

    serialized = json.dumps(compact, ensure_ascii=False, default=str, indent=2)
    if len(serialized) <= max_chars:
        return serialized

    # Truncate memory content safely as a last resort.
    reduced = []
    for memory in memories:
        item = dict(memory)
        item["content"] = str(item.get("content", ""))[:700]
        reduced.append(item)
        candidate = {"memories": reduced, "conversation_summaries": compact["conversation_summaries"]}
        if len(json.dumps(candidate, ensure_ascii=False, default=str)) > max_chars:
            reduced.pop()
            break
    return json.dumps(
        {"memories": reduced, "conversation_summaries": compact["conversation_summaries"]},
        ensure_ascii=False,
        default=str,
        indent=2,
    )
