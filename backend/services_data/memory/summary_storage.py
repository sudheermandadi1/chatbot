from backend.models import ConversationSummary


async def store_conversation_summary(
    db,
    user_id,
    organization_id,
    conversation_id,
    summary_data,
):

    if not summary_data:
        return None

    summary = ConversationSummary(
        user_id=user_id,
        organization_id=organization_id,
        source_conversation_id=conversation_id,
        title=summary_data["title"],
        summary=summary_data["summary"],
        summary_type=summary_data["summary_type"],
    )

    db.add(summary)

    await db.flush()

    return summary