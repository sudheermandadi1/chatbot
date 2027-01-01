import argparse
import asyncio
import sys
from uuid import UUID

from sqlalchemy import select

from backend.database import engine, sessionmaker
from backend.models import Dataset, DatasetAccess, MCPClient, Organization
from backend.security.auth import generate_api_key, hash_api_key


async def create_organization(name: str):
    async with sessionmaker() as db:
        existing = await db.scalar(select(Organization).where(Organization.name == name))
        if existing:
            raise SystemExit("An organization with that name already exists.")
        organization = Organization(name=name)
        db.add(organization)
        await db.commit()
        print(f"Organization ID: {organization.id}")


async def create_client(name: str, organization_id: str, description: str | None):
    try:
        org_id = UUID(organization_id)
    except ValueError as exc:
        raise SystemExit("Invalid organization UUID.") from exc

    async with sessionmaker() as db:
        organization = await db.get(Organization, org_id)
        if organization is None or not organization.is_active:
            raise SystemExit("Active organization not found.")

        raw_key = generate_api_key()
        client = MCPClient(
            organization_id=org_id,
            name=name,
            description=description,
            api_key_hash=hash_api_key(raw_key),
        )
        db.add(client)
        await db.commit()
        print(f"Client ID: {client.id}")
        print(f"API key (shown once): {raw_key}")


async def grant_access(client_id: str, dataset_id: str, can_write: bool):
    try:
        client_uuid = UUID(client_id)
        dataset_uuid = UUID(dataset_id)
    except ValueError as exc:
        raise SystemExit("Invalid client or dataset UUID.") from exc

    async with sessionmaker() as db:
        client = await db.get(MCPClient, client_uuid)
        dataset = await db.get(Dataset, dataset_uuid)
        if client is None or not client.is_active:
            raise SystemExit("Active client not found.")
        if dataset is None:
            raise SystemExit("Dataset not found.")
        if dataset.organization_id != client.organization_id:
            raise SystemExit("Client and dataset belong to different organizations.")

        access = await db.scalar(
            select(DatasetAccess).where(
                DatasetAccess.client_id == client_uuid,
                DatasetAccess.dataset_id == dataset_uuid,
            )
        )
        if access is None:
            access = DatasetAccess(
                client_id=client_uuid,
                dataset_id=dataset_uuid,
                can_read=True,
                can_write=can_write,
            )
            db.add(access)
        else:
            access.can_read = True
            access.can_write = can_write
        await db.commit()
        print("Dataset access granted.")


async def revoke_access(client_id: str, dataset_id: str):
    try:
        client_uuid = UUID(client_id)
        dataset_uuid = UUID(dataset_id)
    except ValueError as exc:
        raise SystemExit("Invalid client or dataset UUID.") from exc

    async with sessionmaker() as db:
        access = await db.scalar(
            select(DatasetAccess).where(
                DatasetAccess.client_id == client_uuid,
                DatasetAccess.dataset_id == dataset_uuid,
            )
        )
        if access is None:
            print("No matching access grant exists.")
            return
        await db.delete(access)
        await db.commit()
        print("Dataset access revoked.")


async def set_client_status(client_id: str, active: bool):
    try:
        client_uuid = UUID(client_id)
    except ValueError as exc:
        raise SystemExit("Invalid client UUID.") from exc

    async with sessionmaker() as db:
        client = await db.get(MCPClient, client_uuid)
        if client is None:
            raise SystemExit("Client not found.")
        client.is_active = active
        await db.commit()
        print("Client activated." if active else "Client deactivated.")


async def run_command(command):
    try:
        await command
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="Manage governed Database MCP clients.")
    commands = parser.add_subparsers(dest="command", required=True)

    org_parser = commands.add_parser("create-organization")
    org_parser.add_argument("--name", required=True)

    client_parser = commands.add_parser("create-client")
    client_parser.add_argument("--name", required=True)
    client_parser.add_argument("--organization-id", required=True)
    client_parser.add_argument("--description")

    grant_parser = commands.add_parser("grant")
    grant_parser.add_argument("--client-id", required=True)
    grant_parser.add_argument("--dataset-id", required=True)
    grant_parser.add_argument("--write", action="store_true")

    revoke_parser = commands.add_parser("revoke")
    revoke_parser.add_argument("--client-id", required=True)
    revoke_parser.add_argument("--dataset-id", required=True)

    disable_parser = commands.add_parser("disable-client")
    disable_parser.add_argument("--client-id", required=True)

    enable_parser = commands.add_parser("enable-client")
    enable_parser.add_argument("--client-id", required=True)

    args = parser.parse_args()
    if args.command == "create-organization":
        command = create_organization(args.name)
    elif args.command == "create-client":
        command = create_client(args.name, args.organization_id, args.description)
    elif args.command == "grant":
        command = grant_access(args.client_id, args.dataset_id, args.write)
    elif args.command == "revoke":
        command = revoke_access(args.client_id, args.dataset_id)
    elif args.command == "disable-client":
        command = set_client_status(args.client_id, False)
    elif args.command == "enable-client":
        command = set_client_status(args.client_id, True)

    asyncio.run(
        run_command(command),
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None,
    )


if __name__ == "__main__":
    main()
