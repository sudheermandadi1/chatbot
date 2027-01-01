from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.services_data.memory.retrieval.config import DEFAULT_CONFIG
from backend.services_data.memory.retrieval.hybrid_retrieval import hybrid_memory_search
from backend.services_data.memory.retrieval.summary_retrieval import retrieve_linked_summaries
from backend.services_data.memory.retrieval.conversation_retrieval import (
    get_conversation_messages,
    search_conversation_history,
)


MEMORY_TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "search_user_memories",
            "description": (
                "Search the authenticated user's stored long-term memories using hybrid "
                "semantic and keyword retrieval. Use this when the initial memories do not "
                "contain enough information about the user's projects, preferences, skills, "
                "decisions, goals, or history. Never provide a user ID or organization ID."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "A focused natural-language search query."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 15, "default": 10},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_linked_summaries",
            "description": (
                "Retrieve conversation summaries linked to memory IDs already returned by "
                "memory retrieval. Use this to understand the history or decisions behind "
                "selected memories. Only summaries owned by the authenticated user are returned."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "memory_ids": {
                        "type": "array",
                        "items": {"type": "string", "format": "uuid"},
                        "minItems": 1,
                        "maxItems": 20,
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                },
                "required": ["memory_ids"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_conversation_history",
            
            "description": (
                "Search the authenticated user's original conversation messages by keyword. "
                "Each result includes role, evidence_type, source, and conversation_id. "
                "The role identifies who authored the message. "
                "A user_message is evidence of what the user wrote. "
                "An assistant_message is evidence of what the assistant wrote, "
                "not evidence that the user requested or accepted the content. "
                "Use this tool when memories and summaries do not provide the exact "
                "historical information needed."
            ),

            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keywords or phrases to search for."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_conversation_details",
            
            "description": (
                "Read a limited page of original messages from a conversation previously "
                "identified in a retrieved summary or history search. "
                "Each message includes role, evidence_type, source, and conversation_id. "
                "Inspect surrounding user and assistant messages to understand the "
                "historical context. Never treat assistant suggestions or examples "
                "as user requests or accepted decisions without explicit evidence "
                "in a user message. Only the authenticated user's own conversations "
                "can be accessed."
            ),

            "parameters": {
                "type": "object",
                "properties": {
                    "conversation_id": {"type": "string", "format": "uuid"},
                    "before_message_id": {"type": "integer", "minimum": 1},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 15},
                },
                "required": ["conversation_id"],
                "additionalProperties": False,
            },
        },
    },
]


def _json_default(value: Any):
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"Cannot JSON serialize {type(value).__name__}")


async def execute_memory_tool(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    db: AsyncSession,
    user_identity,
) -> dict[str, Any]:
    """Execute a memory tool using identity from authenticated application context."""
    user_id = user_identity.user_id
    organization_id = user_identity.organization_id

    if tool_name == "search_user_memories":
        query = str(arguments.get("query", "")).strip()
        if not query:
            return {"results": [], "message": "The search query was empty."}
        limit = max(1, min(int(arguments.get("limit", 10)), 15))
        results = await hybrid_memory_search(
            db,
            user_id=user_id,
            organization_id=organization_id,
            query=query,
            limit=limit,
            config=DEFAULT_CONFIG,
        )
        return {"results": results, "count": len(results)}

    if tool_name == "get_linked_summaries":
        raw_ids = arguments.get("memory_ids", [])
        if not isinstance(raw_ids, list) or not raw_ids:
            return {"results": [], "count": 0}
        try:
            memory_ids = list(dict.fromkeys(UUID(str(value)) for value in raw_ids))
        except (TypeError, ValueError):
            return {"results": [], "message": "One or more memory IDs were invalid."}
        results = await retrieve_linked_summaries(
            db,
            user_id=user_id,
            organization_id=organization_id,
            memory_ids=memory_ids,
            limit=max(1, min(int(arguments.get("limit", 5)), 10)),
        )
        return {"results": results, "count": len(results)}

    if tool_name == "search_conversation_history":
        results = await search_conversation_history(
            db,
            user_id=user_id,
            query=str(arguments.get("query", "")),
            limit=max(1, min(int(arguments.get("limit", 5)), 10)),
        )
        return {"results": results, "count": len(results)}

    if tool_name == "get_conversation_details":
        try:
            conversation_id = UUID(str(arguments["conversation_id"]))
        except (KeyError, TypeError, ValueError):
            return {"messages": [], "message": "Invalid conversation ID."}
        before_id = arguments.get("before_message_id")
        messages = await get_conversation_messages(
            db,
            user_id=user_id,
            conversation_id=conversation_id,
            before_message_id=int(before_id) if before_id is not None else None,
            limit=max(1, min(int(arguments.get("limit", 15)), 20)),
        )
        return {"messages": messages, "count": len(messages)}

    raise ValueError(f"Unknown memory tool: {tool_name}")


async def execute_memory_tool_json(
    tool_name: str,
    arguments_json: str,
    *,
    db: AsyncSession,
    user_identity,
) -> str:
    try:
        arguments = json.loads(arguments_json or "{}")
        if not isinstance(arguments, dict):
            raise ValueError("Tool arguments must be a JSON object.")
        result = await execute_memory_tool(
            tool_name,
            arguments,
            db=db,
            user_identity=user_identity,
        )
        return json.dumps(result, ensure_ascii=False, default=_json_default)
    except Exception as exc:
        # Do not expose SQL, credentials, or internal exception details to the model.
        return json.dumps({"error": f"Memory retrieval failed: {type(exc).__name__}"})
