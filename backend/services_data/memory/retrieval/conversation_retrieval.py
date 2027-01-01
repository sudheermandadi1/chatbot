
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Conversation, Message


def _get_message_evidence_type(role: str) -> str:
    """
    Establish message authorship.

    This is deliberately role-based. It does not guess whether
    an assistant message is a suggestion, example, or explanation.
    """
    if role == "user":
        return "user_message"

    if role == "assistant":
        return "assistant_message"

    return "unknown"


def _serialize_message(
    message: Message,
    *,
    conversation_id: UUID,
    source: str,
) -> dict[str, Any]:
    role = message.role

    return {
        "message_id": message.id,
        "conversation_id": str(conversation_id),
        "role": role,
        "content": message.content,
        "created_at": (
            message.created_at.isoformat()
            if message.created_at
            else None
        ),
        "source": source,
        "evidence_type": _get_message_evidence_type(role),
        "classification_status": "role_based",
    }


async def search_conversation_history(
    db: AsyncSession,
    *,
    user_id: UUID,
    query: str,
    limit: int = 10,
) -> list[dict[str, Any]]:
    query = query.strip()

    if not query:
        return []

    document = func.to_tsvector("simple", Message.content)
    parsed_query = func.plainto_tsquery("simple", query)
    rank = func.ts_rank_cd(document, parsed_query).label("rank")

    statement = (
        select(Message, Conversation.id, rank)
        .join(
            Conversation,
            Conversation.id == Message.conversation_id,
        )
        .where(
            Conversation.owner_user_id == user_id,
            Message.role.in_(["user", "assistant"]),
            document.op("@@")(parsed_query),
        )
        .order_by(
            rank.desc(),
            Message.created_at.desc(),
        )
        .limit(max(1, min(limit, 30)))
    )

    rows = (await db.execute(statement)).all()

    results = []

    for message, conversation_id, score in rows:
        result = _serialize_message(
            message,
            conversation_id=conversation_id,
            source="conversation_history_search",
        )

        result["keyword_score"] = float(score)

        results.append(result)

    return results


async def get_conversation_messages(
    db: AsyncSession,
    *,
    user_id: UUID,
    conversation_id: UUID,
    before_message_id: int | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:

    conversation = await db.scalar(
        select(Conversation.id).where(
            Conversation.id == conversation_id,
            Conversation.owner_user_id == user_id,
        )
    )

    if conversation is None:
        return []

    statement = select(Message).where(
        Message.conversation_id == conversation_id
    )

    if before_message_id is not None:
        statement = statement.where(
            Message.id < before_message_id
        )

    # Fetch newest page, then return it in chronological order.
    rows = (
        await db.scalars(
            statement
            .order_by(Message.id.desc())
            .limit(max(1, min(limit, 50)))
        )
    ).all()

    rows = list(reversed(rows))

    return [
        _serialize_message(
            message,
            conversation_id=conversation_id,
            source="conversation_details",
        )
        for message in rows
    ]
