import argparse
import asyncio
import getpass
import re
import sys
from uuid import UUID

from sqlalchemy import select

from backend.database import engine, sessionmaker
from backend.models import AppUser, Organization
from backend.security.user_auth import hash_password


async def create_admin(organization_id: UUID, email: str, password: str):
    db = sessionmaker()
    try:
        org = await db.get(Organization, organization_id)
        if org is None or not org.is_active:
            raise SystemExit("Organization does not exist or is inactive.")
        if await db.scalar(select(AppUser).where(AppUser.email == email)):
            raise SystemExit("This email already has an account.")
        user = AppUser(
            organization_id=organization_id,
            email=email,
            password_hash=hash_password(password),
            role="admin",
            is_active=True,
        )
        db.add(user)
        await db.commit()
        print(f"Created admin {email} for organization {organization_id}.")
    finally:
        await db.close()
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="Create an organization admin account.")
    parser.add_argument("--organization-id", required=True)
    parser.add_argument("--email", required=True)
    args = parser.parse_args()

    try:
        organization_id = UUID(args.organization_id)
    except ValueError:
        raise SystemExit("Invalid organization UUID.")

    email = args.email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise SystemExit("Enter a valid email address.")

    password = getpass.getpass("New admin password (minimum 12 characters): ")
    confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        raise SystemExit("Passwords do not match.")

    asyncio.run(
        create_admin(organization_id, email, password),
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None,
    )


if __name__ == "__main__":
    main()
