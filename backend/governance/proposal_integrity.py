import hashlib
import hmac
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID


def _canonical_datetime(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc).isoformat()


def _canonical_numbers(value: Any) -> Any:
    """JSONB returns a float such as 1e20 as an integer; hash both alike."""
    if isinstance(value, float) and value.is_integer():
        return int(Decimal(repr(value)))
    if isinstance(value, dict):
        return {key: _canonical_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_canonical_numbers(item) for item in value]
    return value


def calculate_proposal_hash(
    *,
    mutation_id: UUID,
    dataset_id: UUID,
    table_name: str,
    operation: str,
    conditions: list[dict],
    values: dict[str, Any],
    expected_rows: int,
    expires_at: datetime,
) -> str:
    payload = {
        "mutation_id": str(mutation_id),
        "dataset_id": str(dataset_id),
        "table_name": table_name,
        "operation": operation,
        "conditions": _canonical_numbers(conditions),
        "values": _canonical_numbers(values),
        "expected_rows": expected_rows,
        "expires_at": _canonical_datetime(expires_at),
    }

    canonical_payload = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
        allow_nan=False,
    )

    return hashlib.sha256(
        canonical_payload.encode("utf-8")
    ).hexdigest()


def verify_proposal_hash(mutation: Any) -> bool:
    stored_hash = mutation.proposal_hash

    if not isinstance(stored_hash, str) or len(stored_hash) != 64:
        return False

    calculated_hash = calculate_proposal_hash(
        mutation_id=mutation.id,
        dataset_id=mutation.dataset_id,
        table_name=mutation.table_name,
        operation=mutation.operation,
        conditions=mutation.conditions,
        values=mutation.values,
        expected_rows=mutation.expected_rows,
        expires_at=mutation.expires_at,
    )

    return hmac.compare_digest(stored_hash, calculated_hash)