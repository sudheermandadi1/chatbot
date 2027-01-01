
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset, DatasetAccess, MCPClient, Organization


VALID_PERMISSIONS = {"read", "write", "approve"}


async def _validate_client_and_organization(
    client_id: UUID,
    organization_id: UUID,
    db: AsyncSession,
) -> MCPClient:
    client = await db.get(MCPClient, client_id)

    if (
        client is None
        or not client.is_active
        or client.organization_id != organization_id
    ):
        raise ValueError("Client is not authorized.")

    organization = await db.get(Organization, organization_id)

    if organization is None or not organization.is_active:
        raise ValueError("Organization is inactive or unavailable.")

    return client


async def get_authorized_dataset(
    client_id: UUID,
    organization_id: UUID,
    dataset_id: str | UUID,
    db: AsyncSession,
    permission: str = "read",
) -> Dataset:
    if permission not in VALID_PERMISSIONS:
        raise ValueError("Unsupported permission.")

    try:
        parsed_id = UUID(str(dataset_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid dataset ID.") from exc

    await _validate_client_and_organization(
        client_id,
        organization_id,
        db,
    )

    dataset = await db.get(Dataset, parsed_id)

    if dataset is None or dataset.organization_id != organization_id:
        raise ValueError("Dataset not found.")

    access = await db.scalar(
        select(DatasetAccess).where(
            DatasetAccess.client_id == client_id,
            DatasetAccess.dataset_id == parsed_id,
        )
    )

    if access is None:
        raise ValueError("Client does not have access to this dataset.")

    if permission == "read" and not access.can_read:
        raise ValueError("Read permission is required.")

    if permission == "write" and not access.can_write:
        raise ValueError("Write permission is required.")

    if permission == "approve" and not access.can_approve:
        raise ValueError("Approval permission is required.")

    return dataset


async def list_authorized_datasets(
    client_id: UUID,
    organization_id: UUID,
    db: AsyncSession,
) -> list[Dataset]:
    await _validate_client_and_organization(
        client_id,
        organization_id,
        db,
    )

    return list(
        (await db.scalars(
            select(Dataset)
            .join(
                DatasetAccess,
                DatasetAccess.dataset_id == Dataset.id,
            )
            .where(
                DatasetAccess.client_id == client_id,
                DatasetAccess.can_read.is_(True),
                Dataset.organization_id == organization_id,
            )
            .order_by(Dataset.created_at.desc())
        )).all()
    )
