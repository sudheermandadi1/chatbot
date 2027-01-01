
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.governance.authorization import get_authorized_dataset
from backend.governance.proposal_integrity import verify_proposal_hash
from backend.models import (
    Dataset,
    DatasetMutation,
    DatasetMutationApproval,
    MCPClient,
    Organization,
    utc_now,
)


MAX_PENDING_APPROVALS = 100
MAX_REASON_LENGTH = 2000


def _parse_uuid(value: str | UUID, field_name: str) -> UUID:
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"Invalid {field_name}.") from exc


def _validate_reason(reason: str | None) -> str | None:
    if reason is None:
        return None

    reason = reason.strip()

    if len(reason) > MAX_REASON_LENGTH:
        raise ValueError(
            f"Reason cannot exceed {MAX_REASON_LENGTH} characters."
        )

    return reason or None


async def _get_pending_mutation(
    mutation_id: str | UUID,
    dataset_id: str | UUID,
    approver_client_id: UUID,
    organization_id: UUID,
    db: AsyncSession,
) -> DatasetMutation:
    parsed_mutation_id = _parse_uuid(mutation_id, "mutation ID")
    parsed_dataset_id = _parse_uuid(dataset_id, "dataset ID")

    # Lock the request so two approvers cannot decide simultaneously.
    mutation = await db.scalar(
        select(DatasetMutation)
        .where(
            DatasetMutation.id == parsed_mutation_id,
            DatasetMutation.dataset_id == parsed_dataset_id,
        )
        .with_for_update()
    )

    if mutation is None:
        raise ValueError("Mutation request not found.")

    # Verify the approver has approval permission for this dataset.
    await get_authorized_dataset(
        approver_client_id,
        organization_id,
        parsed_dataset_id,
        db,
        permission="approve",
    )

    if mutation.status != "pending":
        raise ValueError("Mutation request is no longer pending.")

    if mutation.approval_status != "pending":
        raise ValueError("Mutation request is not awaiting approval.")


    if mutation.requester_client_id == approver_client_id:
        raise ValueError("A client cannot approve its own request.")

    requester = await db.get(MCPClient, mutation.requester_client_id)

    if (
        requester is None
        or not requester.is_active
        or requester.organization_id != organization_id
    ):
        raise ValueError("The requesting client is unavailable.")

    organization = await db.get(Organization, organization_id)

    if organization is None or not organization.is_active:
        raise ValueError("Organization is inactive or unavailable.")

    now = utc_now()

    expires_at = mutation.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if expires_at <= now:
        mutation.status = "expired"
        await db.commit()
        raise ValueError("Mutation request has expired.")

    return mutation


async def list_pending_mutation_approvals(
    approver_client_id: UUID,
    organization_id: UUID,
    db: AsyncSession,
    limit: int = MAX_PENDING_APPROVALS,
) -> list[dict[str, Any]]:

    if not 1 <= limit <= MAX_PENDING_APPROVALS:
        raise ValueError(
            f"Limit must be between 1 and {MAX_PENDING_APPROVALS}."
        )

    organization = await db.get(Organization, organization_id)
    approver = await db.get(MCPClient, approver_client_id)

    if (
        organization is None
        or not organization.is_active
        or approver is None
        or not approver.is_active
        or approver.organization_id != organization_id
    ):
        raise ValueError("Client is not authorized.")

    now = utc_now()

    # Mark expired pending proposals as expired.
    await db.execute(
        update(DatasetMutation)
        .where(
            DatasetMutation.dataset_id.in_(
                select(Dataset.id).where(
                    Dataset.organization_id == organization_id
                )
            ),
            DatasetMutation.status == "pending",
            DatasetMutation.approval_status == "pending",
            DatasetMutation.expires_at <= now,
        )
        .values(status="expired")
    )
    await db.commit()

    statement = (
        select(DatasetMutation)
        .join(
            Dataset,
            Dataset.id == DatasetMutation.dataset_id,
        )
        .where(
            Dataset.organization_id == organization_id,
            DatasetMutation.status == "pending",
            DatasetMutation.approval_status == "pending",
            DatasetMutation.expires_at > now,
            DatasetMutation.requester_client_id.is_not(None),
            DatasetMutation.requester_client_id != approver_client_id,
        )
        .order_by(DatasetMutation.created_at.asc())
        .limit(limit)
    )

    requests = (await db.scalars(statement)).all()
    results = []

    for mutation in requests:
        try:
            await get_authorized_dataset(
                approver_client_id,
                organization_id,
                mutation.dataset_id,
                db,
                permission="approve",
            )
        except ValueError:
            continue

        if not verify_proposal_hash(mutation):
            continue

        requester = await db.get(
            MCPClient,
            mutation.requester_client_id,
        )
        dataset = await db.get(Dataset, mutation.dataset_id)

        if requester is None or dataset is None:
            continue

        results.append(
            {
                "mutation_id": str(mutation.id),
                "dataset_id": str(mutation.dataset_id),
                "dataset_name": dataset.original_filename,
                "requester_client_id": str(requester.id),
                "requester_name": requester.name,
                "operation": mutation.operation,
                "table_name": mutation.table_name,
                "conditions": mutation.conditions,
                "values": mutation.values,
                "expected_rows": mutation.expected_rows,
                "created_at": mutation.created_at.isoformat(),
                "expires_at": mutation.expires_at.isoformat(),
                "approval_status": mutation.approval_status,
            }
        )

    return results

async def _record_decision(
    *,
    mutation_id: str | UUID,
    dataset_id: str | UUID,
    approver_client_id: UUID,
    organization_id: UUID,
    decision: str,
    reason: str | None,
    db: AsyncSession,
) -> dict[str, Any]:
    if decision not in {"approved", "rejected"}:
        raise ValueError("Invalid approval decision.")

    parsed_reason = _validate_reason(reason)

    try:
        mutation = await _get_pending_mutation(
            mutation_id,
            dataset_id,
            approver_client_id,
            organization_id,
            db,
        )

        # Verify the proposal before accepting an approval decision.
        if not verify_proposal_hash(mutation):
            raise ValueError(
                "Mutation proposal integrity verification failed. "
                "The request cannot be approved or rejected."
            )

        now = utc_now()

        approval = DatasetMutationApproval(
            mutation_id=mutation.id,
            requester_client_id=mutation.requester_client_id,
            approver_client_id=approver_client_id,
            decision=decision,
            proposal_hash=mutation.proposal_hash,
            reason=parsed_reason,
            created_at=now,
        )

        db.add(approval)

        mutation.approver_client_id = approver_client_id
        mutation.approval_reason = parsed_reason
        mutation.approval_status = decision

        if decision == "approved":
            mutation.approved_at = now
            mutation.rejected_at = None
        else:
            mutation.rejected_at = now
            mutation.approved_at = None

        await db.commit()

        return {
            "success": True,
            "mutation_id": str(mutation.id),
            "dataset_id": str(mutation.dataset_id),
            "decision": decision,
            "requester_client_id": str(
                mutation.requester_client_id
            ),
            "approver_client_id": str(approver_client_id),
            "reason": parsed_reason,
            "decided_at": now.isoformat(),
        }

    except Exception:
        await db.rollback()
        raise


async def approve_dataset_mutation(
    mutation_id: str | UUID,
    dataset_id: str | UUID,
    approver_client_id: UUID,
    organization_id: UUID,
    db: AsyncSession,
    reason: str | None = None,
) -> dict[str, Any]:
    return await _record_decision(
        mutation_id=mutation_id,
        dataset_id=dataset_id,
        approver_client_id=approver_client_id,
        organization_id=organization_id,
        decision="approved",
        reason=reason,
        db=db,
    )


async def reject_dataset_mutation(
    mutation_id: str | UUID,
    dataset_id: str | UUID,
    approver_client_id: UUID,
    organization_id: UUID,
    db: AsyncSession,
    reason: str | None = None,
) -> dict[str, Any]:
    return await _record_decision(
        mutation_id=mutation_id,
        dataset_id=dataset_id,
        approver_client_id=approver_client_id,
        organization_id=organization_id,
        decision="rejected",
        reason=reason,
        db=db,
    )
