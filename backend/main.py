
import asyncio
import logging
import hmac
import os

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Header
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from backend.database import get_db, Base, engine
from backend.schemas import ChatRequest, ChatResponse
from backend.services import generate_response
from backend.models import Message, Conversation, AppUser,Organization
from backend.security.auth import authenticate_api_key
from backend.security.user_auth import (
    UserIdentity, get_current_user, authenticate_user_token,
    issue_user_token, hash_password, verify_password,
)
from backend.governance.authorization import get_authorized_dataset
from backend.governance.audit_service import write_audit_log
from backend.governance.mutation_approval_service import (
    list_pending_mutation_approvals,
    approve_dataset_mutation,
    reject_dataset_mutation,
)
from backend.dataset_services import import_csv_file, get_dataset
from backend.dataset_tools import (
    confirm_dataset_mutation,
    cancel_dataset_mutation,
)

from backend.api.external_datasets import router as external_datasets_router
from backend.api.admin_mcp_clients import router as admin_mcp_clients_router


from backend.services_data.memory.schedular import (
    schedule_memory_extraction,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="Multimodal Agent API")
app.include_router(external_datasets_router)
app.include_router(admin_mcp_clients_router)

MAX_FILE_SIZE = 20 * 1024 * 1024


class MutationActionRequest(BaseModel):
    pending_id: str
    dataset_id: str
    confirmation_token: str | None = None


class MutationDecisionRequest(BaseModel):
    mutation_id: str
    dataset_id: str
    reason: str | None = None


class LoginRequest(BaseModel):
    email: str
    password: str


class CreateUserRequest(BaseModel):
    email: str
    password: str
    organization_id: str | None = None  # Accepted for backward compatibility; never used as authority.
    role: str = "user"


def _is_governed_dataset(dataset) -> bool:
    return (
        dataset.organization_id is not None
        or dataset.owner_client_id is not None
    )


async def _authenticate_bearer_client(
    authorization: str | None,
    db: AsyncSession,
):
    if not authorization:
        raise HTTPException(
            status_code=401,
            detail="Bearer API key required.",
        )

    scheme, _, api_key = authorization.partition(" ")

    if scheme.lower() != "bearer" or not api_key:
        raise HTTPException(
            status_code=401,
            detail="Bearer API key required.",
        )

    try:
        return await authenticate_api_key(api_key, db)
    except ValueError as exc:
        raise HTTPException(
            status_code=401,
            detail="Invalid or inactive API client.",
        ) from exc


async def _authorize_mutation_actor(
    db: AsyncSession,
    authorization: str | None,
    internal_token: str | None,
    dataset_id: str,
):
    try:
        dataset = await get_dataset(dataset_id, db)
    except ValueError as exc:
        raise HTTPException(
            status_code=404,
            detail="Dataset not found.",
        ) from exc

    configured_internal = os.getenv(
        "INTERNAL_MUTATION_API_TOKEN", ""
    )

    internal_token_valid = (
        len(configured_internal) >= 32
        and internal_token is not None
        and hmac.compare_digest(
            internal_token,
            configured_internal,
        )
    )

    # Internal token is restricted to legacy, ungoverned datasets.
    if internal_token_valid:
        if _is_governed_dataset(dataset):
            raise HTTPException(
                status_code=403,
                detail=(
                    "Internal token cannot access governed datasets. "
                    "Use an authorized application API key."
                ),
            )

        return None, dataset

    identity = await _authenticate_bearer_client(
        authorization,
        db,
    )

    try:
        authorized_dataset = await get_authorized_dataset(
            identity.client_id,
            identity.organization_id,
            dataset_id,
            db,
            permission="write",
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=403,
            detail="Not authorized to mutate this dataset.",
        ) from exc

    return identity, authorized_dataset


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/auth/login")
async def login(request: LoginRequest, db: AsyncSession = Depends(get_db)):
    email = request.email.strip().lower()
    user = await db.scalar(
        select(AppUser).where(AppUser.email == email, AppUser.is_active.is_(True))
    )
    if user is None or not await asyncio.to_thread(verify_password, request.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    try:
        token = issue_user_token(user)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": int(os.getenv("USER_TOKEN_TTL_MINUTES", "60")) * 60,
        "user": {
            "id": str(user.id),
            "email": user.email,
            "organization_id": str(user.organization_id),
            "role": user.role,
        },
    }


@app.get("/auth/me")
async def get_me(user: UserIdentity = Depends(get_current_user)):
    return {
        "id": str(user.user_id),
        "email": user.email,
        "organization_id": str(user.organization_id),
        "role": user.role,
    }


@app.post("/auth/users", status_code=201)
async def create_user(
    request: CreateUserRequest,
    admin: UserIdentity = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if admin.role != "admin":
        raise HTTPException(status_code=403, detail="Organization admin role required.")
    email = request.email.strip().lower()
    if "@" not in email or len(email) > 320:
        raise HTTPException(status_code=400, detail="A valid email address is required.")
    if request.role not in {"user", "admin"}:
        raise HTTPException(status_code=400, detail="Role must be user or admin.")
    if request.organization_id and str(admin.organization_id) != request.organization_id:
        raise HTTPException(status_code=403, detail="Cannot create users in another organization.")
    if await db.scalar(select(AppUser).where(AppUser.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    try:
        password_hash = await asyncio.to_thread(hash_password, request.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    user = AppUser(
        organization_id=admin.organization_id,
        email=email,
        password_hash=password_hash,
        role=request.role,
        is_active=True,
    )
    db.add(user)
    await write_audit_log(
        db, atomic=True, interface="admin", tool_name="employee_management",
        operation="create_employee", status="success",
        organization_id=admin.organization_id, actor_user_id=admin.user_id,
        details={"employee_email": email, "employee_role": request.role},
    )
    await db.commit()
    await db.refresh(user)
    return {
        "id": str(user.id), "email": user.email,
        "organization_id": str(user.organization_id), "role": user.role,
    }


@app.post("/datasets/upload")
async def upload_dataset(
    file: UploadFile = File(...),
    user: UserIdentity = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(
            status_code=400,
            detail="Please upload a CSV file.",
        )

    try:
        file_bytes = await file.read(MAX_FILE_SIZE + 1)

        if not file_bytes:
            raise HTTPException(
                status_code=400,
                detail="The uploaded CSV file is empty.",
            )

        if len(file_bytes) > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=413,
                detail="CSV file exceeds the 20 MB limit.",
            )

        dataset = await import_csv_file(
            file_bytes=file_bytes,
            filename=file.filename,
            db=db,
            organization_id=user.organization_id,
            owner_user_id=user.user_id,
        )

        return {
            "dataset_id": str(dataset.id),
            "filename": dataset.original_filename,
            "row_count": dataset.row_count,
            "table_name": dataset.table_name,
        }

    except HTTPException:
        raise

    except ValueError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except Exception as exc:
        await db.rollback()
        logger.exception("CSV upload failed")
        raise HTTPException(
            status_code=500,
            detail="Could not import the CSV dataset.",
        ) from exc

    finally:
        await file.close()


@app.post("/chat", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    user: UserIdentity = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        dataset_id = (
            str(request.dataset_id)
            if getattr(request, "dataset_id", None)
            else None
        )

        active_dataset_table = None

        if dataset_id:
            dataset = await get_dataset(dataset_id, db)
            if (
                dataset.organization_id != user.organization_id
                or (
                    dataset.owner_user_id != user.user_id
                    and user.role != "admin"
                )
            ):
                raise HTTPException(status_code=403, detail="Dataset access denied.")
            active_dataset_table = dataset.table_name

        if request.conversation_id is not None:
            conversation = await db.get(
                Conversation,
                request.conversation_id,
            )

            if conversation is None or conversation.owner_user_id != user.user_id:
                raise HTTPException(
                    status_code=404,
                    detail="Conversation not found.",
                )
        else:
            conversation = Conversation(
                title=request.message[:30],
                owner_user_id=user.user_id,
            )
            db.add(conversation)
            await db.commit()
            await db.refresh(conversation)

        user_msg = Message(
            conversation_id=conversation.id,
            role="user",
            content=request.message,
        )
        db.add(user_msg)
        await db.commit()

        messages = (
            await db.scalars(
                select(Message)
                .where(
                    Message.conversation_id == conversation.id
                )
                .order_by(Message.id.asc())
            )
        ).all()

        history = [
            {
                "role": msg.role,
                "content": msg.content,
            }
            for msg in messages
        ]

        # Read the id now: a tool rollback expires ORM objects, and an async
        # session cannot reload them implicitly on attribute access.
        conversation_id = conversation.id

        generated = await generate_response(
            history=history,
            active_dataset_id=dataset_id,
            active_dataset_table=active_dataset_table,
            db=db,
            actor_user_id=user.user_id,
            user_identity=user,
        )

        reply = generated["response"]
        pending_mutation = generated.get("pending_mutation")

        assistant_msg = Message(
            conversation_id=conversation_id,
            role="assistant",
            content=reply,
        )
        db.add(assistant_msg)
        await db.commit()

        try:

            await schedule_memory_extraction(
                db=db,
                conversation_id=conversation_id,
                user_id=user.user_id,
            )

        except Exception:

            logger.exception(
                "Could not schedule conversation memory extraction."
            )

        return ChatResponse(
            conversation_id=conversation_id,
            reply=reply,
            pending_mutations=pending_mutation,
        )

    except HTTPException:
        await db.rollback()
        raise

    except ValueError as exc:
        await db.rollback()
        logger.exception("Invalid chat or dataset request")
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except Exception as exc:
        await db.rollback()
        logger.exception("Chat request failed")
        raise HTTPException(
            status_code=502,
            detail="Chat generation or a connected tool failed.",
        ) from exc


# ---------------------------------------------------------
# Application approval endpoints
# ---------------------------------------------------------

@app.get("/datasets/mutations/approvals/pending")
async def get_pending_approvals(
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
    authorization: str | None = Header(
        default=None,
        alias="Authorization",
    ),
):
    identity = await _authenticate_bearer_client(
        authorization,
        db,
    )

    try:
        results = await list_pending_mutation_approvals(
            approver_client_id=identity.client_id,
            organization_id=identity.organization_id,
            db=db,
            limit=limit,
        )

        return {
            "success": True,
            "count": len(results),
            "approvals": results,
        }

    except ValueError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=403,
            detail=str(exc),
        ) from exc

    except Exception as exc:
        await db.rollback()
        logger.exception("Could not list pending approvals")
        raise HTTPException(
            status_code=500,
            detail="Could not retrieve pending approvals.",
        ) from exc


@app.post("/datasets/mutations/approvals/approve")
async def approve_mutation(
    request: MutationDecisionRequest,
    db: AsyncSession = Depends(get_db),
    authorization: str | None = Header(
        default=None,
        alias="Authorization",
    ),
):
    identity = await _authenticate_bearer_client(
        authorization,
        db,
    )

    try:
        dataset = await get_authorized_dataset(
            identity.client_id,
            identity.organization_id,
            request.dataset_id,
            db,
            permission="approve",
        )

        result = await approve_dataset_mutation(
            mutation_id=request.mutation_id,
            dataset_id=request.dataset_id,
            approver_client_id=identity.client_id,
            organization_id=identity.organization_id,
            db=db,
            reason=request.reason,
        )

        await write_audit_log(
            db,
            interface="http",
            tool_name="approve_mutation",
            operation="approve_dataset_mutation",
            status="success",
            client_id=identity.client_id,
            organization_id=identity.organization_id,
            dataset_id=dataset.id,
            details={
                "mutation_id": request.mutation_id,
                "decision": "approved",
            },
        )

        return result

    except ValueError as exc:
        await db.rollback()
        await write_audit_log(
            db,
            interface="http",
            tool_name="approve_mutation",
            operation="approve_dataset_mutation",
            status="rejected",
            client_id=identity.client_id,
            organization_id=identity.organization_id,
            dataset_id=request.dataset_id,
            details={
                "mutation_id": request.mutation_id,
                "reason": str(exc),
            },
        )
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except Exception as exc:
        await db.rollback()
        logger.exception("Mutation approval failed")
        raise HTTPException(
            status_code=500,
            detail="Could not approve the dataset mutation.",
        ) from exc


@app.post("/datasets/mutations/approvals/reject")
async def reject_mutation(
    request: MutationDecisionRequest,
    db: AsyncSession = Depends(get_db),
    authorization: str | None = Header(
        default=None,
        alias="Authorization",
    ),
):
    identity = await _authenticate_bearer_client(
        authorization,
        db,
    )

    try:
        dataset = await get_authorized_dataset(
            identity.client_id,
            identity.organization_id,
            request.dataset_id,
            db,
            permission="approve",
        )

        result = await reject_dataset_mutation(
            mutation_id=request.mutation_id,
            dataset_id=request.dataset_id,
            approver_client_id=identity.client_id,
            organization_id=identity.organization_id,
            db=db,
            reason=request.reason,
        )

        await write_audit_log(
            db,
            interface="http",
            tool_name="reject_mutation",
            operation="reject_dataset_mutation",
            status="success",
            client_id=identity.client_id,
            organization_id=identity.organization_id,
            dataset_id=dataset.id,
            details={
                "mutation_id": request.mutation_id,
                "decision": "rejected",
            },
        )

        return result

    except ValueError as exc:
        await db.rollback()
        await write_audit_log(
            db,
            interface="http",
            tool_name="reject_mutation",
            operation="reject_dataset_mutation",
            status="rejected",
            client_id=identity.client_id,
            organization_id=identity.organization_id,
            dataset_id=request.dataset_id,
            details={
                "mutation_id": request.mutation_id,
                "reason": str(exc),
            },
        )
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except Exception as exc:
        await db.rollback()
        logger.exception("Mutation rejection failed")
        raise HTTPException(
            status_code=500,
            detail="Could not reject the dataset mutation.",
        ) from exc


# ---------------------------------------------------------
# Mutation confirmation and cancellation
# ---------------------------------------------------------

@app.post("/datasets/mutations/confirmation")
async def confirm_mutation(
    request: MutationActionRequest,
    db: AsyncSession = Depends(get_db),
    authorization: str | None = Header(
        default=None,
        alias="Authorization",
    ),
    internal_token: str | None = Header(
        default=None,
        alias="X-Internal-Mutation-Token",
    ),
):
    identity = None
    user_identity = None

    try:
        if authorization and authorization.lower().startswith("bearer "):
            bearer_value = authorization.split(" ", 1)[1].strip()
        else:
            bearer_value = ""
        if bearer_value and not bearer_value.startswith("mcp_"):
            try:
                user_identity = await authenticate_user_token(bearer_value, db)
            except ValueError as exc:
                raise HTTPException(status_code=401, detail=str(exc)) from exc
            dataset = await get_dataset(request.dataset_id, db)
            if (
                dataset.owner_user_id != user_identity.user_id
                or dataset.organization_id != user_identity.organization_id
            ):
                raise HTTPException(status_code=403, detail="Only the dataset owner can confirm this mutation.")
        else:
            identity, dataset = await _authorize_mutation_actor(
                db, authorization, internal_token, request.dataset_id
            )

        result = await confirm_dataset_mutation(
            pending_id=request.pending_id,
            dataset_id=request.dataset_id,
            db=db,
            confirmation_token=request.confirmation_token,
            executor_client_id=identity.client_id if identity else None,
            executor_user_id=user_identity.user_id if user_identity else None,
        )

        await write_audit_log(
            db,
            interface="http",
            tool_name="confirm_mutation",
            operation="mutate_dataset",
            status="success",
            client_id=identity.client_id if identity else None,
            actor_user_id=user_identity.user_id if user_identity else None,
            organization_id=(
                identity.organization_id if identity
                else user_identity.organization_id if user_identity else None
            ),
            dataset_id=dataset.id,
            details={
                "rows_affected": result.get("rows_affected", 0),
                "executor_client_id": (
                    str(identity.client_id) if identity else None
                ),
            },
        )

        return result

    except HTTPException:
        raise

    except ValueError as exc:
        await db.rollback()
        await write_audit_log(
            db,
            interface="http",
            tool_name="confirm_mutation",
            operation="mutate_dataset",
            status="rejected",
            client_id=identity.client_id if identity else None,
            actor_user_id=user_identity.user_id if user_identity else None,
            organization_id=(
                identity.organization_id if identity
                else user_identity.organization_id if user_identity else None
            ),
            dataset_id=request.dataset_id,
        )
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except Exception as exc:
        await db.rollback()
        logger.exception("Mutation confirmation failed")
        raise HTTPException(
            status_code=500,
            detail="Could not confirm the dataset mutation.",
        ) from exc


@app.post("/datasets/mutations/cancel")
async def cancel_mutation(
    request: MutationActionRequest,
    db: AsyncSession = Depends(get_db),
    authorization: str | None = Header(
        default=None,
        alias="Authorization",
    ),
    internal_token: str | None = Header(
        default=None,
        alias="X-Internal-Mutation-Token",
    ),
):
    identity = None
    user_identity = None

    try:
        if authorization and authorization.lower().startswith("bearer "):
            bearer_value = authorization.split(" ", 1)[1].strip()
        else:
            bearer_value = ""
        if bearer_value and not bearer_value.startswith("mcp_"):
            try:
                user_identity = await authenticate_user_token(bearer_value, db)
            except ValueError as exc:
                raise HTTPException(status_code=401, detail=str(exc)) from exc
            dataset = await get_dataset(request.dataset_id, db)
            if (
                dataset.owner_user_id != user_identity.user_id
                or dataset.organization_id != user_identity.organization_id
            ):
                raise HTTPException(status_code=403, detail="Only the dataset owner can cancel this mutation.")
        else:
            identity, dataset = await _authorize_mutation_actor(
                db, authorization, internal_token, request.dataset_id
            )

        result = await cancel_dataset_mutation(
            pending_id=request.pending_id,
            dataset_id=request.dataset_id,
            db=db,
            requester_client_id=identity.client_id if identity else None,
            requester_user_id=user_identity.user_id if user_identity else None,
        )

        await write_audit_log(
            db,
            interface="http",
            tool_name="cancel_mutation",
            operation="cancel_mutation",
            status="success",
            client_id=identity.client_id if identity else None,
            actor_user_id=user_identity.user_id if user_identity else None,
            organization_id=(
                identity.organization_id if identity
                else user_identity.organization_id if user_identity else None
            ),
            dataset_id=dataset.id,
        )

        return result

    except HTTPException:
        raise

    except ValueError as exc:
        await db.rollback()
        await write_audit_log(
            db,
            interface="http",
            tool_name="cancel_mutation",
            operation="cancel_mutation",
            status="rejected",
            client_id=identity.client_id if identity else None,
            actor_user_id=user_identity.user_id if user_identity else None,
            organization_id=(
                identity.organization_id if identity
                else user_identity.organization_id if user_identity else None
            ),
            dataset_id=request.dataset_id,
        )
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except Exception as exc:
        await db.rollback()
        logger.exception("Mutation cancellation failed")
        raise HTTPException(
            status_code=500,
            detail="Could not cancel the dataset mutation.",
        ) from exc
