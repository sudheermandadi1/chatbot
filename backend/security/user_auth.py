import base64
import hashlib
import hmac
import json
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models import AppUser, Organization

user_bearer = HTTPBearer(auto_error=False)
TOKEN_ISSUER = "multimodal-agent-api"
TOKEN_TTL_MINUTES = int(os.getenv("USER_TOKEN_TTL_MINUTES", "60"))


@dataclass(frozen=True)
class UserIdentity:
    user_id: UUID
    organization_id: UUID
    email: str
    role: str


def _secret() -> bytes:
    value = os.getenv("USER_JWT_SECRET", "")
    if len(value) < 32:
        raise RuntimeError("USER_JWT_SECRET must contain at least 32 characters.")
    return value.encode()


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValueError("Password must contain at least 12 characters.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
    return "pbkdf2_sha256$310000$%s$%s" % (
        base64.urlsafe_b64encode(salt).decode(),
        base64.urlsafe_b64encode(digest).decode(),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, rounds, salt_text, digest_text = stored.split("$", 3)
        if algorithm != "pbkdf2_sha256" or int(rounds) != 310_000:
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode())
        expected = base64.urlsafe_b64decode(digest_text.encode())
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def issue_user_token(user: AppUser) -> str:
    now = datetime.now(timezone.utc)
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "iss": TOKEN_ISSUER,
        "sub": str(user.id),
        "org": str(user.organization_id),
        "role": user.role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=TOKEN_TTL_MINUTES)).timestamp()),
        "jti": secrets.token_urlsafe(12),
    }
    signing_input = _b64(json.dumps(header, separators=(",", ":")).encode()) + "." + _b64(
        json.dumps(payload, separators=(",", ":")).encode()
    )
    signature = hmac.new(_secret(), signing_input.encode(), hashlib.sha256).digest()
    return signing_input + "." + _b64(signature)


async def authenticate_user_token(token: str, db: AsyncSession) -> UserIdentity:
    try:
        header_part, payload_part, signature_part = token.split(".")
        header = json.loads(base64.urlsafe_b64decode(
            header_part + "=" * (-len(header_part) % 4)
        ))
        if header != {"alg": "HS256", "typ": "JWT"}:
            raise ValueError("Unsupported token header.")
        signing_input = header_part + "." + payload_part
        expected = hmac.new(_secret(), signing_input.encode(), hashlib.sha256).digest()
        supplied = base64.urlsafe_b64decode(
            signature_part + "=" * (-len(signature_part) % 4)
        )
        # Reject non-canonical Base64 encodings as well as invalid signatures.
        # This prevents textual token tampering in unused Base64 padding bits.
        if _b64(supplied) != signature_part:
            raise ValueError("Invalid token signature encoding.")
        if not hmac.compare_digest(expected, supplied):
            raise ValueError("Invalid token signature.")
        payload = json.loads(base64.urlsafe_b64decode(
            payload_part + "=" * (-len(payload_part) % 4)
        ))
        now = int(datetime.now(timezone.utc).timestamp())
        if payload.get("iss") != TOKEN_ISSUER or int(payload["exp"]) <= now:
            raise ValueError("Token expired or invalid.")
        user_id = UUID(payload["sub"])
        organization_id = UUID(payload["org"])
    except Exception as exc:
        raise ValueError("Invalid or expired user token.") from exc

    user = await db.get(AppUser, user_id)
    org = await db.get(Organization, organization_id)
    if (
        user is None or not user.is_active
        or user.organization_id != organization_id
        or org is None or not org.is_active
        or user.role != payload.get("role")
    ):
        raise ValueError("User or organization is inactive.")
    return UserIdentity(user.id, user.organization_id, user.email, user.role)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(user_bearer),
    db: AsyncSession = Depends(get_db),
) -> UserIdentity:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="User bearer token required.")
    try:
        return await authenticate_user_token(credentials.credentials, db)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
