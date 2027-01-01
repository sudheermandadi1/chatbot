import logging
from uuid import UUID

from backend.database import sessionmaker
from backend.models import MCPAuditLog

logger = logging.getLogger(__name__)


async def write_audit_log(
    db=None,
    *,
    interface: str,
    tool_name: str,
    operation: str,
    status: str,
    client_id: UUID | None = None,
    actor_user_id: UUID | None = None,
    organization_id: UUID | None = None,
    dataset_id: UUID | None = None,
    details: dict | None = None,
    atomic: bool = False,
) -> bool:
    """Persist an audit event.

    By default the event is written in an independent transaction for legacy
    callers. With ``atomic=True``, it is added to the supplied session so the
    caller's business change and audit record commit or roll back together.
    """
    try:
        if atomic:
            if db is None:
                raise ValueError("A database session is required for an atomic audit event.")
            db.add(MCPAuditLog(
                interface=interface,
                tool_name=tool_name,
                operation=operation,
                status=status,
                client_id=client_id,
                actor_user_id=actor_user_id,
                organization_id=organization_id,
                dataset_id=dataset_id,
                details=details or {},
            ))
            return True
        async with sessionmaker() as audit_db:
            audit_db.add(MCPAuditLog(
                interface=interface,
                tool_name=tool_name,
                operation=operation,
                status=status,
                client_id=client_id,
                actor_user_id=actor_user_id,
                organization_id=organization_id,
                dataset_id=dataset_id,
                details=details or {},
            ))
            await audit_db.commit()
        return True
    except Exception:
        logger.exception("Could not persist MCP audit event")
        if atomic:
            raise
        return False
