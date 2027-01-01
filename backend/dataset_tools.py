
import logging
import hashlib
import hmac
import os
import re
from typing import Any
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4
from backend.governance.proposal_integrity import (
    calculate_proposal_hash,
    verify_proposal_hash,
)


from backend.models import (
    DatasetMutation,
    DatasetMutationApproval,
    utc_now,
)
from sqlalchemy import (
    MetaData,
    Table,
    and_,
    delete,
    select,
    text,
    update,
)

from backend.database import engine
from backend.dataset_services import get_dataset
from backend.sql_validator import validate_dataset_select


logger = logging.getLogger(__name__)

MAX_QUERY_ROWS = 100
MAX_MUTATION_ROWS = 100

TABLE_PATTERN = re.compile(r"dataset_[a-f0-9]{32}\Z")






def _confirmation_token(
    pending_id: UUID,
    dataset_id: UUID,
    expires_at: datetime,
    proposal_hash: str,
) -> str:
    secret = os.getenv("MUTATION_CONFIRMATION_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError(
            "MUTATION_CONFIRMATION_SECRET must contain at least 32 characters."
        )

    payload = (
        f"{pending_id}:{dataset_id}:"
        f"{int(expires_at.timestamp())}:{proposal_hash}"
    )
    signature = hmac.new(
        secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    return f"{int(expires_at.timestamp())}.{signature}"


def _validate_confirmation_token(
    token: str | None,
    pending: DatasetMutation,
) -> None:
    if not token:
        raise ValueError("A valid preview confirmation token is required.")

    if not verify_proposal_hash(pending):
        raise ValueError("Mutation proposal integrity verification failed.")

    expected = _confirmation_token(
        pending.id,
        pending.dataset_id,
        pending.expires_at,
        pending.proposal_hash,
    )

    if not hmac.compare_digest(token, expected):
        raise ValueError("Invalid mutation confirmation token.")

async def _get_dataset_and_table(dataset_id: str, db):
    dataset = await get_dataset(dataset_id, db)
    table_name = dataset.table_name

    if not TABLE_PATTERN.fullmatch(table_name):
        raise ValueError("Invalid dataset table name.")

    return dataset, table_name


def get_dataset_table(connection, table_name: str) -> Table:
    if not TABLE_PATTERN.fullmatch(table_name):
        raise ValueError("Invalid dataset table.")

    return Table(
        table_name,
        MetaData(),
        autoload_with=connection,
    )


def coerce_value(column, value):
    """Convert a requested value to the column's type, or raise ValueError.

    Without this, PostgreSQL silently rounds 2.7 to 3 in an integer column,
    and "abc" is only rejected after the user has already confirmed.
    """
    if value is None:
        return None

    try:
        python_type = column.type.python_type
    except NotImplementedError:
        return value

    error = ValueError(
        f"Invalid value {value!r} for column '{column.name}' ({column.type})."
    )

    if isinstance(value, (dict, list)):
        raise error

    if python_type is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
            return value.strip().lower() == "true"
        raise error

    if python_type in (int, float, Decimal):
        if isinstance(value, bool):
            raise error
        try:
            number = Decimal(str(value).strip())
        except InvalidOperation as exc:
            raise error from exc
        if not number.is_finite():
            raise error
        if python_type is int:
            if not -(2**63) <= number < 2**63 or number != number.to_integral_value():
                raise error
            return int(number)
        return float(number)

    if python_type is str:
        return str(value)

    return value


def build_conditions(table: Table, conditions: list[dict]):
    if not isinstance(conditions, list) or not conditions:
        raise ValueError(
            "At least one filter condition is required."
        )

    expressions = []

    for item in conditions:
        if not isinstance(item, dict):
            raise ValueError("Each condition must be an object.")

        name = item.get("column")
        operator = item.get("operator")
        value = item.get("value")

        if not isinstance(name, str) or name not in table.c:
            raise ValueError(f"Unknown column: {name}")

        col = table.c[name]

        if operator in {">", ">=", "<", "<="}:
            if value is None:
                raise ValueError(f"'{operator}' requires a value.")
            value = coerce_value(col, value)
        elif operator in {"=", "!="}:
            value = coerce_value(col, value)
        elif operator in {"in", "not_in"} and isinstance(value, list):
            if any(element is None for element in value):
                raise ValueError(f"'{operator}' cannot contain null; use is_null.")
            value = [coerce_value(col, element) for element in value]

        if operator == "=":
            expr = col.is_(None) if value is None else col == value

        elif operator == "!=":
            expr = col.is_not(None) if value is None else col != value

        elif operator == ">":
            expr = col > value

        elif operator == ">=":
            expr = col >= value

        elif operator == "<":
            expr = col < value

        elif operator == "<=":
            expr = col <= value

        elif operator == "in":
            if not isinstance(value, list) or not value:
                raise ValueError("'in' requires a non-empty list.")
            expr = col.in_(value)

        elif operator == "not_in":
            if not isinstance(value, list) or not value:
                raise ValueError("'not_in' requires a non-empty list.")
            expr = col.not_in(value)

        elif operator == "is_null":
            expr = col.is_(None)

        elif operator == "is_not_null":
            expr = col.is_not(None)

        else:
            raise ValueError(f"Unsupported operator: {operator}")

        expressions.append(expr)

    return and_(*expressions)


async def query_dataset(
    dataset_id: str,
    sql: str,
    db,
) -> dict[str, Any]:
    _, table_name = await _get_dataset_and_table(dataset_id, db)

    logger.info("Query requested for dataset table: %s", table_name)

    safe_sql = validate_dataset_select(sql, table_name)

    async with engine.connect() as connection:
        async with connection.begin():
            await connection.execute(text("SET TRANSACTION READ ONLY"))
            await connection.execute(
                text("SET LOCAL statement_timeout = '10s'")
            )

            # Run the validated SQL verbatim. text() would treat ':word'
            # inside a string literal as a bind parameter.
            result = await connection.exec_driver_sql(
                safe_sql, execution_options={"no_parameters": True}
            )
            rows = result.fetchmany(MAX_QUERY_ROWS + 1)

            if len(rows) > MAX_QUERY_ROWS:
                raise ValueError(
                    f"Query returned more than {MAX_QUERY_ROWS} rows. "
                    "Add a LIMIT or a narrower filter."
                )

            data = [
                dict(row._mapping)
                for row in rows
            ]

    return {
        "success": True,
        "sql": safe_sql,
        "row_count": len(data),
        "results": data,
    }


async def preview_dataset_mutation(
    dataset_id: str,
    operation: str,
    conditions: list[dict],
    db,
    values: dict[str, Any] | None = None,
    requester_client_id: UUID | None = None,
    requester_user_id: UUID | None = None,
) -> dict[str, Any]:
    operation = operation.lower()

    if operation not in {"update", "delete"}:
        raise ValueError("Only UPDATE and DELETE are supported.")

    if operation == "update" and not values:
        raise ValueError("Update values cannot be empty.")

    if values is not None and not isinstance(values, dict):
        raise ValueError("Update values must be an object.")

    dataset, table_name = await _get_dataset_and_table(dataset_id, db)

    is_governed = (
        dataset.organization_id is not None
        or dataset.owner_client_id is not None
    )

    is_user_owned = dataset.owner_user_id is not None
    if is_user_owned:
        if requester_user_id != dataset.owner_user_id:
            raise ValueError("Only the dataset owner can preview mutations.")
        if requester_client_id is not None:
            raise ValueError("Do not mix user and MCP client identities.")
    elif is_governed and requester_client_id is None:
        raise ValueError(
            "An authenticated application identity is required "
            "to mutate a governed dataset."
        )

    if not is_governed and requester_client_id is not None:
        raise ValueError(
            "Application identity cannot be used for an ungoverned dataset."
        )

    async with engine.connect() as connection:
        async with connection.begin():
            await connection.execute(text("SET TRANSACTION READ ONLY"))

            table = await connection.run_sync(get_dataset_table, table_name)
            where_clause = build_conditions(table, conditions)

            if operation == "delete":
                values = None
            else:
                if any(name not in table.c for name in values):
                    raise ValueError("Unknown column in update values.")
                values = {
                    name: coerce_value(table.c[name], value)
                    for name, value in values.items()
                }

            count = (await connection.execute(
                select(text("count(*)"))
                .select_from(table)
                .where(where_clause)
            )).scalar_one()

            sample_result = await connection.execute(
                select(*list(table.c))
                .where(where_clause)
                .limit(10)
            )

            samples = [
                dict(row._mapping)
                for row in sample_result.fetchall()
            ]

    if count == 0:
        return {
            "success": True,
            "operation": operation,
            "matching_rows": 0,
            "sample_rows": [],
            "requires_confirmation": False,
            "message": "No records match these conditions.",
        }

    if count > MAX_MUTATION_ROWS:
        raise ValueError(
            f"Operation matches {count} rows; maximum is "
            f"{MAX_MUTATION_ROWS}. Narrow the conditions."
        )

    pending_id = uuid4()

    expires_at = utc_now() + timedelta(minutes=10)

    pending = DatasetMutation(
        id=pending_id,
        dataset_id=dataset.id,
        table_name=table_name,
        operation=operation,
        conditions=conditions,
        values=values or {},
        expected_rows=count,
        status="pending",
        expires_at=expires_at,
        requester_client_id=requester_client_id,
        requester_user_id=requester_user_id,
        approval_status=(
            "pending" if is_governed and not is_user_owned else "not_approved"
        ),
    )


    pending.proposal_hash = calculate_proposal_hash(
    mutation_id=pending.id,
    dataset_id=pending.dataset_id,
    table_name=pending.table_name,
    operation=pending.operation,
    conditions=pending.conditions,
    values=pending.values,
    expected_rows=pending.expected_rows,
    expires_at=pending.expires_at,
)


    confirmation_token = _confirmation_token(
    pending.id,
    pending.dataset_id,
    pending.expires_at,
    pending.proposal_hash,
)

    db.add(pending)
    await db.commit()

    return {
        "success": True,
        "pending_id": str(pending_id),
        "confirmation_token": confirmation_token,
        "operation": operation,
        "matching_rows": count,
        "sample_rows": samples,
        "requires_confirmation": True,
        "requires_approval": is_governed and not is_user_owned,
        "approval_status": pending.approval_status,
        "message": (
            "Preview completed. No changes were made. "
            + (
                "A separate application approval is required "
                "before execution."
                if is_governed and not is_user_owned
                else "Explicit confirmation by the authenticated dataset owner is required."
            )
        ),
    }


async def confirm_dataset_mutation(
    pending_id: str,
    dataset_id: str,
    db,
    confirmation_token: str | None = None,
    executor_client_id: UUID | None = None,
    executor_user_id: UUID | None = None,
) -> dict[str, Any]:

    try:
        mutation_id = UUID(str(pending_id))
        requested_dataset_id = UUID(str(dataset_id))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError("Invalid mutation or dataset ID.") from exc

    try:
        pending = await db.scalar(
            select(DatasetMutation)
            .where(DatasetMutation.id == mutation_id)
            .with_for_update()
        )

        if pending is None:
            raise ValueError("Pending mutation not found.")

        if pending.dataset_id != requested_dataset_id:
            raise ValueError(
                "This operation belongs to another dataset."
            )

        dataset = await get_dataset(str(requested_dataset_id), db)

        is_governed = (
            dataset.organization_id is not None
            or dataset.owner_client_id is not None
        )

        if dataset.owner_user_id is not None:
            if executor_user_id is None or pending.requester_user_id != executor_user_id:
                raise ValueError("Only the authenticated user who requested this mutation can confirm it.")
            if dataset.owner_user_id != executor_user_id:
                raise ValueError("Only the dataset owner can confirm mutations.")

        elif is_governed:
            if executor_client_id is None:
                raise ValueError(
                    "Authenticated application identity is required."
                )

            if pending.requester_client_id != executor_client_id:
                raise ValueError(
                    "Only the application that requested this mutation "
                    "can execute it."
                )

            if pending.approval_status != "approved":
                raise ValueError(
                    "Mutation has not received the required "
                    "application approval."
                )
            approval = await db.scalar(
                select(DatasetMutationApproval)
                .where(
                    DatasetMutationApproval.mutation_id == pending.id
                )
                .with_for_update()
            )

            if approval is None:
                raise ValueError(
                    "Approval record not found. Mutation cannot execute."
                )

            if approval.decision != "approved":
                raise ValueError(
                    "Mutation does not have an approved decision."
                )

            if approval.requester_client_id != pending.requester_client_id:
                raise ValueError(
                    "Approval requester does not match the mutation requester."
                )

            if approval.approver_client_id != pending.approver_client_id:
                raise ValueError(
                    "Approval identity does not match the mutation record."
                )

            if (
                not pending.proposal_hash
                or approval.proposal_hash != pending.proposal_hash
            ):
                raise ValueError(
                    "Approved proposal hash does not match the mutation."
                )
        else:
            if executor_client_id is not None or executor_user_id is not None:
                raise ValueError(
                    "Authenticated identity cannot execute an ungoverned local mutation."
                )
        _validate_confirmation_token(confirmation_token, pending)

        if pending.status == "completed":
            return {
                "success": True,
                "operation": pending.operation,
                "rows_affected": pending.rows_affected,
                "message": "Mutation was already completed.",
            }

        if pending.status != "pending":
            raise ValueError(
                f"Mutation cannot be executed. Status: {pending.status}"
            )

        if pending.expires_at <= utc_now():
            pending.status = "expired"
            await db.commit()
            raise ValueError(
                "Mutation preview expired. Generate a new preview."
            )

        _, table_name = await _get_dataset_and_table(
            str(requested_dataset_id),
            db,
        )

        if table_name != pending.table_name:
            raise ValueError("Dataset metadata has changed.")

        connection = await db.connection()

        await connection.execute(
            text(
                f'LOCK TABLE "{table_name}" '
                'IN SHARE ROW EXCLUSIVE MODE'
            )
        )

        table = await connection.run_sync(get_dataset_table, table_name)

        where_clause = build_conditions(
            table,
            pending.conditions,
        )

        current_count = (await connection.execute(
            select(text("count(*)"))
            .select_from(table)
            .where(where_clause)
        )).scalar_one()

        if current_count != pending.expected_rows:
            raise ValueError(
                "Matching rows changed since preview. "
                "Generate a new preview."
            )

        if current_count > MAX_MUTATION_ROWS:
            raise ValueError("Mutation row limit exceeded.")

        if pending.operation == "update":
            values = pending.values

            if (
                not values
                or any(name not in table.c for name in values)
            ):
                raise ValueError("Invalid update values.")

            result = await connection.execute(
                update(table)
                .where(where_clause)
                .values(**values)
            )

        elif pending.operation == "delete":
            result = await connection.execute(
                delete(table).where(where_clause)
            )

        else:
            raise ValueError("Invalid pending operation.")

        if result.rowcount != pending.expected_rows:
            raise ValueError(
                "Affected row count changed. Transaction rolled back."
            )

        rows_affected = result.rowcount

        pending.status = "completed"
        pending.completed_at = utc_now()
        pending.rows_affected = rows_affected

        await db.commit()

        return {
            "success": True,
            "operation": pending.operation,
            "rows_affected": rows_affected,
            "message": "Dataset mutation completed successfully.",
        }

    except Exception:
        await db.rollback()
        raise




async def cancel_dataset_mutation(
    pending_id: str,
    dataset_id: str,
    db,
    requester_client_id: UUID | None = None,
    requester_user_id: UUID | None = None,
) -> dict[str, Any]:

    try:
        mutation_id = UUID(str(pending_id))
        requested_dataset_id = UUID(str(dataset_id))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError("Invalid mutation or dataset ID.") from exc

    try:
        pending = await db.scalar(
            select(DatasetMutation)
            .where(DatasetMutation.id == mutation_id)
            .with_for_update()
        )

        if pending is None:
            raise ValueError("Pending mutation not found.")

        if pending.dataset_id != requested_dataset_id:
            raise ValueError(
                "This operation belongs to another dataset."
            )

        dataset = await get_dataset(str(requested_dataset_id), db)

        is_governed = (
            dataset.organization_id is not None
            or dataset.owner_client_id is not None
        )

        if dataset.owner_user_id is not None:
            if requester_user_id != dataset.owner_user_id or pending.requester_user_id != requester_user_id:
                raise ValueError("Only the requesting dataset owner can cancel this mutation.")
        elif is_governed:
            if requester_client_id is None or pending.requester_client_id != requester_client_id:
                raise ValueError("Only the requesting application can cancel this mutation.")


        if pending.status != "pending":
            raise ValueError(
                f"Cannot cancel mutation with status: {pending.status}"
            )

        pending.status = "cancelled"

        await db.commit()

        return {
            "success": True,
            "cancelled": True,
            "message": "Pending mutation cancelled. No changes were made.",
        }

    except Exception:
        await db.rollback()
        raise