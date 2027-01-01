
import logging
import sys
from contextvars import ContextVar
from typing import Annotated
from uuid import UUID

import uvicorn
from mcp.server.fastmcp import FastMCP
from typing import Any, Literal
from pydantic import BaseModel, Field

from backend.database import sessionmaker
from backend.dataset_services import (
    get_dataset_schema as fetch_dataset_schema,
)
from backend.dataset_tools import (
    cancel_dataset_mutation,
    confirm_dataset_mutation,
    preview_dataset_mutation,
    query_dataset,
)
from backend.governance.audit_service import write_audit_log
from backend.governance.authorization import (
    get_authorized_dataset,
    list_authorized_datasets,
)
from backend.governance.mutation_approval_service import (
    approve_dataset_mutation,
    list_pending_mutation_approvals,
    reject_dataset_mutation,
)
from backend.security.auth import authenticate_api_key


logger = logging.getLogger(__name__)

class MutationCondition(BaseModel):
    column: str = Field(
        description="Exact column name from the active dataset schema."
    )

    operator: Literal[
        "=", "!=", ">", ">=", "<", "<=",
        "in", "not_in", "is_null", "is_not_null"
    ] = Field(
        description="Comparison operator used to filter dataset records."
    )

    value: Any = Field(
        description=(
            "Value used for comparison. For 'in' and 'not_in', "
            "provide a list of values. This field is required."
        )
    )


# ---------------------------------------------------------
# AUTHENTICATED CLIENT CONTEXT
# ---------------------------------------------------------

_current_client_id: ContextVar[UUID | None] = ContextVar(
    "mcp_client_id",
    default=None,
)

_current_organization_id: ContextVar[UUID | None] = ContextVar(
    "mcp_organization_id",
    default=None,
)


def _identity() -> tuple[UUID, UUID]:
    """
    Retrieve the identity established by authentication middleware.

    Identity is never accepted from MCP tool arguments.
    """

    client_id = _current_client_id.get()
    organization_id = _current_organization_id.get()

    if client_id is None or organization_id is None:
        raise ValueError("MCP client identity is missing.")

    return client_id, organization_id


# ---------------------------------------------------------
# AUTHENTICATION MIDDLEWARE
# ---------------------------------------------------------

class BearerAuthenticationMiddleware:
    """
    Authenticate every Streamable HTTP request to the MCP endpoint.

    Validates the supplied API key and establishes the authenticated
    client and organization identities for the current request.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):

        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")

        if not (path == "/mcp" or path.startswith("/mcp/")):
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))

        authorization = headers.get(
            b"authorization", b""
        ).decode("latin-1")

        scheme, _, api_key = authorization.partition(" ")

        if scheme.lower() != "bearer" or not api_key:
            await self._unauthorized(
                send,
                "Bearer API key required.",
            )
            return

        try:
            async with sessionmaker() as db:
                identity = await authenticate_api_key(api_key, db)

        except ValueError:
            await self._unauthorized(
                send,
                "Invalid or inactive API key.",
            )
            return

        client_token = _current_client_id.set(
            identity.client_id
        )

        organization_token = _current_organization_id.set(
            identity.organization_id
        )

        try:
            await self.app(scope, receive, send)

        finally:
            _current_client_id.reset(client_token)
            _current_organization_id.reset(organization_token)

    @staticmethod
    async def _unauthorized(send, message):

        body = message.encode("utf-8")

        await send({
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (
                    b"content-length",
                    str(len(body)).encode("ascii"),
                ),
                (b"www-authenticate", b"Bearer"),
            ],
        })

        await send({
            "type": "http.response.body",
            "body": body,
        })


# ---------------------------------------------------------
# MCP SERVER INITIALIZATION
# ---------------------------------------------------------

# Stateless HTTP ensures each request is authenticated independently.
# Identity is established from the API key on every request.
mcp = FastMCP(
    "Governed Database MCP",
    stateless_http=True,
)


# ---------------------------------------------------------
# AUDIT LOGGING
# ---------------------------------------------------------

async def _audit(
    client_id,
    organization_id,
    dataset_id,
    tool,
    operation,
    status,
    details=None,
):
    await write_audit_log(
        interface="mcp",
        tool_name=tool,
        operation=operation,
        status=status,
        client_id=client_id,
        organization_id=organization_id,
        dataset_id=dataset_id,
        details=details or {},
    )


# ---------------------------------------------------------
# TOOL 1: LIST DATASETS
# ---------------------------------------------------------

@mcp.tool()
async def list_datasets() -> dict:
    """
    Retrieve all datasets that the currently authenticated client
    is authorized to read.

    Use this tool when:
    - The user wants to see their available datasets.
    - You need to discover dataset IDs before querying a dataset.
    - You need to identify an uploaded dataset by its filename.

    The tool automatically determines the authenticated client.
    Do not request or provide client IDs or organization IDs.

    Returns dataset IDs, filenames, row counts, and creation timestamps.
    """

    client_id, organization_id = _identity()

    async with sessionmaker() as db:

        datasets = await list_authorized_datasets(
            client_id,
            organization_id,
            db,
        )

        await _audit(
            client_id,
            organization_id,
            None,
            "list_datasets",
            "list",
            "success",
            {"count": len(datasets)},
        )

        return {
            "datasets": [
                {
                    "dataset_id": str(item.id),
                    "filename": item.original_filename,
                    "row_count": item.row_count,
                    "created_at": item.created_at.isoformat(),
                }
                for item in datasets
            ]
        }


# ---------------------------------------------------------
# TOOL 2: GET DATASET SCHEMA
# ---------------------------------------------------------

@mcp.tool()
async def get_dataset_schema(
    dataset_id: Annotated[
        str,
        Field(
            description=(
                "Unique identifier (UUID) of the dataset whose schema "
                "you want to inspect. Obtain this ID from list_datasets "
                "or from the response returned after uploading a dataset. "
                "Do not use the filename as the dataset ID."
            ),
            min_length=1,
        ),
    ],
) -> dict:
    """
    Retrieve the column definitions and structural information
    of a dataset the authenticated client is authorized to read.

    Use this tool before constructing SQL queries or planning
    dataset mutations.

    It helps identify:
    - Available column names.
    - Column data types.
    - Dataset structure.

    Always inspect the schema instead of assuming column names
    or data types.
    """

    client_id, organization_id = _identity()

    async with sessionmaker() as db:

        try:
            dataset = await get_authorized_dataset(
                client_id,
                organization_id,
                dataset_id,
                db,
                "read",
            )

            result = await fetch_dataset_schema(
                str(dataset.id),
                db,
            )

            await _audit(
                client_id,
                organization_id,
                dataset.id,
                "get_dataset_schema",
                "read_schema",
                "success",
            )

            return result

        except Exception:
            await _audit(
                client_id,
                organization_id,
                None,
                "get_dataset_schema",
                "read_schema",
                "rejected",
            )
            raise


# ---------------------------------------------------------
# TOOL 3: QUERY DATASET RECORDS
# ---------------------------------------------------------

@mcp.tool()
async def query_dataset_records(
    dataset_id: Annotated[
        str,
        Field(
            description=(
                "Unique UUID of the dataset against which the SQL query "
                "must execute. Obtain this identifier from list_datasets. "
                "The dataset must be accessible to the authenticated client."
            ),
            min_length=1,
        ),
    ],
    sql: Annotated[
        str,
        Field(
            description=(
                "A SQL SELECT statement used to retrieve records from "
                "the specified dataset. Construct the query using the "
                "actual table and column names obtained from "
                "get_dataset_schema. Only read-only SELECT queries are "
                "permitted. Do not provide INSERT, UPDATE, DELETE, DROP, "
                "ALTER, CREATE, or other data-modification statements. "
                "Use appropriate WHERE, ORDER BY, GROUP BY, and aggregate "
                "functions when needed to answer the user's question."
            ),
            min_length=1,
        ),
    ],
) -> dict:
    """
    Execute a validated, read-only SQL query against an authorized dataset.

    Use this tool when the user asks to:
    - Retrieve specific records.
    - Filter or sort dataset rows.
    - Calculate aggregates and summaries.
    - Group records by columns.
    - Analyze data using SQL.

    First inspect the dataset schema if column names or data types
    are not already known.

    This tool cannot modify dataset records. Use the mutation
    workflow tools for UPDATE or DELETE operations.
    """

    client_id, organization_id = _identity()

    async with sessionmaker() as db:

        try:
            dataset = await get_authorized_dataset(
                client_id,
                organization_id,
                dataset_id,
                db,
                "read",
            )

            result = await query_dataset(
                str(dataset.id),
                sql,
                db,
            )

            await _audit(
                client_id,
                organization_id,
                dataset.id,
                "query_dataset_records",
                "query",
                "success",
                {
                    "row_count": result.get("row_count", 0),
                },
            )

            return result

        except Exception:
            await _audit(
                client_id,
                organization_id,
                None,
                "query_dataset_records",
                "query",
                "rejected",
            )
            raise


# ---------------------------------------------------------
# TOOL 4: PREVIEW DATASET CHANGE
# ---------------------------------------------------------

@mcp.tool()
async def preview_dataset_change(
    dataset_id: Annotated[
        str,
        Field(
            description=(
                "Unique UUID of the dataset that the user wants to modify. "
                "Obtain this identifier from list_datasets. The authenticated "
                "client must have write access to this dataset."
            ),
            min_length=1,
        ),
    ],
    operation: Annotated[
        str,
        Field(
            description=(
                "Type of data modification to preview. Supported operations "
                "are UPDATE and DELETE. Use UPDATE when the user wants to "
                "change existing column values. Use DELETE when the user "
                "wants to remove matching records. This tool only previews "
                "the requested operation; it does not immediately commit "
                "the changes."
            ),
            examples=["UPDATE", "DELETE"],
        ),
    ],
    conditions: list[MutationCondition],
    values: Annotated[
        dict | None,
        Field(
            description=(
                "Dictionary mapping column names to their new values for "
                "an UPDATE operation. Example: {'status': 'inactive', "
                "'age': 30}. Use actual column names and compatible values "
                "based on the dataset schema. This parameter is not needed "
                "for DELETE operations. Do not include columns that the "
                "user did not request to change."
            ),
        ),
    ] = None,
) -> dict:
    """
    Preview an UPDATE or DELETE operation against an authorized dataset.

    This tool does not directly commit the requested modification.

    It evaluates the supplied conditions and returns information
    about matching records and the mutation approval workflow.

    Use this tool before executing any dataset modification.

    Workflow:
    1. Identify the dataset using list_datasets.
    2. Inspect its columns using get_dataset_schema.
    3. Construct the operation, conditions, and update values.
    4. Call this tool to preview the proposed modification.
    5. Explain the preview and approval status to the user.

    Do not assume that previewing a mutation means it has been approved
    or executed. Follow the returned approval workflow.
    """

    client_id, organization_id = _identity()

    async with sessionmaker() as db:

        try:
            dataset = await get_authorized_dataset(
                client_id,
                organization_id,
                dataset_id,
                db,
                "write",
            )

            result = await preview_dataset_mutation(
                dataset_id=str(dataset.id),
                operation=operation,
                conditions=[c.model_dump() for c in conditions],
                values=values,
                db=db,
                requester_client_id=client_id,
            )

            await _audit(
                client_id,
                organization_id,
                dataset.id,
                "preview_dataset_change",
                operation,
                "success",
                {
                    "matching_rows": result.get(
                        "matching_rows", 0
                    ),
                    "approval_status": result.get(
                        "approval_status"
                    ),
                },
            )

            return result

        except Exception:
            await _audit(
                client_id,
                organization_id,
                None,
                "preview_dataset_change",
                operation,
                "rejected",
            )
            raise


# ---------------------------------------------------------
# TOOL 5: CONFIRM DATASET CHANGE
# ---------------------------------------------------------

@mcp.tool()
async def confirm_dataset_change(
    dataset_id: Annotated[
        str,
        Field(
            description=(
                "UUID of the dataset associated with the previously "
                "approved mutation. Use the dataset ID returned by "
                "list_datasets or the original mutation preview."
            ),
            min_length=1,
        ),
    ],
    pending_id: Annotated[
        str,
        Field(
            description=(
                "Unique identifier of the pending mutation request that "
                "was previously created by preview_dataset_change. "
                "Use the pending_id returned by that workflow. Do not "
                "generate or guess this identifier."
            ),
            min_length=1,
        ),
    ],
    confirmation_token: Annotated[
        str,
        Field(
            description=(
                "Exact confirmation token associated with the pending "
                "mutation. Obtain this token from the authorized mutation "
                "confirmation workflow. Pass it unchanged. Do not generate, "
                "modify, or guess the token."
            ),
            min_length=1,
        ),
    ],
) -> dict:
    """
    Confirm and execute a previously approved dataset mutation.

    This tool is used only after the mutation has passed the required
    approval workflow.

    Required information:
    - The original dataset ID.
    - The pending mutation ID.
    - The exact confirmation token.

    Do not call this tool merely because the user requested an UPDATE
    or DELETE operation.

    Verify that the approval workflow has completed and that the
    confirmation information belongs to the intended mutation.

    The backend independently validates the mutation and the
    authenticated client's execution permissions.
    """

    client_id, organization_id = _identity()

    async with sessionmaker() as db:

        try:
            dataset = await get_authorized_dataset(
                client_id,
                organization_id,
                dataset_id,
                db,
                "write",
            )

            result = await confirm_dataset_mutation(
                pending_id=pending_id,
                dataset_id=str(dataset.id),
                db=db,
                confirmation_token=confirmation_token,
                executor_client_id=client_id,
            )

            await _audit(
                client_id,
                organization_id,
                dataset.id,
                "confirm_dataset_change",
                "confirm_mutation",
                "success",
                {
                    "pending_id": pending_id,
                    "rows_affected": result.get(
                        "rows_affected", 0
                    ),
                },
            )

            return result

        except Exception:
            await _audit(
                client_id,
                organization_id,
                None,
                "confirm_dataset_change",
                "confirm_mutation",
                "rejected",
                {
                    "pending_id": pending_id,
                },
            )
            raise


# ---------------------------------------------------------
# TOOL 6: CANCEL DATASET CHANGE
# ---------------------------------------------------------

@mcp.tool()
async def cancel_dataset_change(
    dataset_id: Annotated[
        str,
        Field(
            description=(
                "UUID of the dataset associated with the pending mutation "
                "request. Obtain this from the original mutation workflow."
            ),
            min_length=1,
        ),
    ],
    pending_id: Annotated[
        str,
        Field(
            description=(
                "Unique identifier of the pending mutation request that "
                "the authenticated requester wants to cancel. Obtain this "
                "from the preview or pending mutation response. This tool "
                "can only cancel a mutation belonging to the authenticated "
                "requester, subject to backend authorization."
            ),
            min_length=1,
        ),
    ],
) -> dict:
    """
    Cancel a pending dataset mutation request created by the
    currently authenticated client.

    Use this tool when the requester wants to withdraw a mutation
    before it is executed.

    This tool does not cancel another client's mutation request.

    You must provide the original dataset ID and pending mutation ID.
    """

    client_id, organization_id = _identity()

    async with sessionmaker() as db:

        try:
            dataset = await get_authorized_dataset(
                client_id,
                organization_id,
                dataset_id,
                db,
                "write",
            )

            result = await cancel_dataset_mutation(
                pending_id=pending_id,
                dataset_id=str(dataset.id),
                db=db,
                requester_client_id=client_id,
            )

            await _audit(
                client_id,
                organization_id,
                dataset.id,
                "cancel_dataset_change",
                "cancel_mutation",
                "success",
                {
                    "requester_client_id": str(client_id),
                },
            )

            return result

        except Exception:
            await _audit(
                client_id,
                organization_id,
                None,
                "cancel_dataset_change",
                "cancel_mutation",
                "rejected",
            )
            raise


# ---------------------------------------------------------
# TOOL 7: LIST PENDING APPROVALS
# ---------------------------------------------------------

@mcp.tool()
async def list_pending_approvals(
    limit: Annotated[
        int,
        Field(
            description=(
                "Maximum number of pending mutation approval requests "
                "to retrieve in one response. Use a smaller value when "
                "the user requests a limited list. The default is 100."
            ),
            ge=1,
            le=100,
        ),
    ] = 100,
) -> dict:
    """
    Retrieve pending mutation requests that the authenticated client
    is authorized to approve.

    Use this tool when:
    - The user wants to review pending approval requests.
    - The authenticated client acts as an approver.
    - You need to identify a mutation before approving or rejecting it.

    Only approval requests accessible to the authenticated approver
    within their organization are returned.

    The tool does not approve or reject any request.
    """

    client_id, organization_id = _identity()

    async with sessionmaker() as db:

        try:
            requests = await list_pending_mutation_approvals(
                approver_client_id=client_id,
                organization_id=organization_id,
                db=db,
                limit=limit,
            )

            await _audit(
                client_id,
                organization_id,
                None,
                "list_pending_approvals",
                "list_approvals",
                "success",
                {
                    "count": len(requests),
                },
            )

            return {
                "pending_approvals": requests,
            }

        except Exception:
            await _audit(
                client_id,
                organization_id,
                None,
                "list_pending_approvals",
                "list_approvals",
                "rejected",
            )
            raise


# ---------------------------------------------------------
# TOOL 8: APPROVE DATASET CHANGE
# ---------------------------------------------------------

@mcp.tool()
async def approve_dataset_change(
    dataset_id: Annotated[
        str,
        Field(
            description=(
                "UUID of the dataset associated with the mutation "
                "request that the authenticated approver wants to approve. "
                "Obtain this ID from list_pending_approvals."
            ),
            min_length=1,
        ),
    ],
    mutation_id: Annotated[
        str,
        Field(
            description=(
                "Unique identifier of the mutation request to approve. "
                "Obtain the exact mutation_id from list_pending_approvals. "
                "Do not use the pending_id unless the backend explicitly "
                "returns the same identifier for both fields."
            ),
            min_length=1,
        ),
    ],
    reason: Annotated[
        str | None,
        Field(
            description=(
                "Optional explanation or justification for approving "
                "the requested dataset modification. Provide a concise "
                "reason when the approver supplies one. Leave null when "
                "no explanation is provided."
            ),
        ),
    ] = None,
) -> dict:
    """
    Approve a pending dataset mutation request submitted by another client.

    Use this tool when the authenticated client has the required
    approver permissions and explicitly decides to approve a request.

    Before approval:
    1. Retrieve requests using list_pending_approvals.
    2. Identify the correct mutation.
    3. Review its dataset, requested operation, and other available details.
    4. Obtain the approver's decision.

    Approval does not necessarily execute the mutation immediately.
    The requester may still need to complete the confirmation workflow.

    The backend validates the approver's permissions and organizational
    authorization.
    """

    client_id, organization_id = _identity()

    async with sessionmaker() as db:

        try:
            result = await approve_dataset_mutation(
                mutation_id=mutation_id,
                dataset_id=dataset_id,
                approver_client_id=client_id,
                organization_id=organization_id,
                db=db,
                reason=reason,
            )

            await _audit(
                client_id,
                organization_id,
                result["dataset_id"],
                "approve_dataset_change",
                "approve_mutation",
                "success",
                {
                    "mutation_id": result["mutation_id"],
                    "requester_client_id": result[
                        "requester_client_id"
                    ],
                    "approver_client_id": str(client_id),
                    "reason": result["reason"],
                },
            )

            return result

        except Exception:
            await _audit(
                client_id,
                organization_id,
                dataset_id,
                "approve_dataset_change",
                "approve_mutation",
                "rejected",
                {
                    "approver_client_id": str(client_id),
                },
            )
            raise


# ---------------------------------------------------------
# TOOL 9: REJECT DATASET CHANGE
# ---------------------------------------------------------

@mcp.tool()
async def reject_dataset_change(
    dataset_id: Annotated[
        str,
        Field(
            description=(
                "UUID of the dataset associated with the mutation "
                "request that the authenticated approver wants to reject. "
                "Obtain this ID from list_pending_approvals."
            ),
            min_length=1,
        ),
    ],
    mutation_id: Annotated[
        str,
        Field(
            description=(
                "Unique identifier of the mutation request to reject. "
                "Obtain the exact mutation_id from list_pending_approvals. "
                "Do not generate or guess this identifier."
            ),
            min_length=1,
        ),
    ],
    reason: Annotated[
        str | None,
        Field(
            description=(
                "Optional explanation describing why the mutation request "
                "is being rejected. Include a concise justification when "
                "the approver provides one. Leave null when no reason "
                "is supplied."
            ),
        ),
    ] = None,
) -> dict:
    """
    Reject a pending dataset mutation request submitted by another client.

    Use this tool when the authenticated client has the required
    approver permissions and explicitly decides to reject a request.

    Before rejection:
    1. Retrieve requests using list_pending_approvals.
    2. Identify the correct mutation request.
    3. Review the requested operation.
    4. Obtain the approver's rejection decision.

    The rejection reason is optional.

    The backend validates the approver's permissions and organizational
    authorization.
    """

    client_id, organization_id = _identity()

    async with sessionmaker() as db:

        try:
            result = await reject_dataset_mutation(
                mutation_id=mutation_id,
                dataset_id=dataset_id,
                approver_client_id=client_id,
                organization_id=organization_id,
                db=db,
                reason=reason,
            )

            await _audit(
                client_id,
                organization_id,
                result["dataset_id"],
                "reject_dataset_change",
                "reject_mutation",
                "success",
                {
                    "mutation_id": result["mutation_id"],
                    "requester_client_id": result[
                        "requester_client_id"
                    ],
                    "approver_client_id": str(client_id),
                    "reason": result["reason"],
                },
            )

            return result

        except Exception:
            await _audit(
                client_id,
                organization_id,
                dataset_id,
                "reject_dataset_change",
                "reject_mutation",
                "rejected",
                {
                    "approver_client_id": str(client_id),
                },
            )
            raise


# ---------------------------------------------------------
# APPLICATION ENTRY POINT
# ---------------------------------------------------------

def create_app():
    app = mcp.streamable_http_app()
    return BearerAuthenticationMiddleware(app)


if __name__ == "__main__":

    import os

    host = os.getenv(
        "MCP_SERVER_HOST",
        "127.0.0.1",
    )

    port = int(
        os.getenv("MCP_SERVER_PORT", "8003")
    )

    uvicorn.run(
        create_app(),
        host=host,
        port=port,
        # psycopg's async mode cannot run on Windows' default Proactor loop.
        loop="asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto",
    )
