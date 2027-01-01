import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models import MCPClient, Organization

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class ClientIdentity:
    client_id: UUID
    organization_id: UUID
    name: str


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def generate_api_key() -> str:
    return "mcp_" + secrets.token_urlsafe(36)


async def authenticate_api_key(api_key: str, db: AsyncSession) -> ClientIdentity:
    if not api_key or not api_key.startswith("mcp_"):
        raise ValueError("Invalid API key.")

    client = await db.scalar(
        select(MCPClient).where(
            MCPClient.api_key_hash == hash_api_key(api_key),
            MCPClient.is_active.is_(True),
        )
    )
    if client is None:
        raise ValueError("Invalid or inactive API key.")

    organization = await db.get(Organization, client.organization_id)
    if organization is None or not organization.is_active:
        raise ValueError("Organization is inactive.")

    client.last_used_at = datetime.now(timezone.utc)
    await db.commit()

    return ClientIdentity(client.id, client.organization_id, client.name)


async def get_current_client(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> ClientIdentity:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="Bearer API key required.")
    try:
        return await authenticate_api_key(credentials.credentials, db)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
