from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models import AppUser, Dataset, DatasetAccess, MCPClient
from backend.security.auth import generate_api_key, hash_api_key
from backend.security.user_auth import UserIdentity, get_current_user
from backend.governance.audit_service import write_audit_log

router = APIRouter(prefix="/admin", tags=["Company admin"])


class CreateMCPClientRequest(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=2000)


class DatasetPermissionRequest(BaseModel):
    can_read: bool = True
    can_write: bool = False
    can_approve: bool = False


class ClientStatusRequest(BaseModel):
    is_active: bool


class EmployeeStatusRequest(BaseModel):
    is_active: bool


async def require_admin(user: UserIdentity = Depends(get_current_user)) -> UserIdentity:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Organization admin role required.")
    return user


def _uuid(value: str, label: str) -> UUID:
    try:
        return UUID(value)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid {label}.") from exc


@router.post("/mcp-clients", status_code=status.HTTP_201_CREATED)
async def create_mcp_client(
    request: CreateMCPClientRequest,
    admin: UserIdentity = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    name = request.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Client name cannot be empty.")
    raw_key = generate_api_key()
    client = MCPClient(
        organization_id=admin.organization_id,
        name=name,
        description=request.description,
        api_key_hash=hash_api_key(raw_key),
        is_active=True,
    )
    db.add(client)
    await db.flush()  # Assign the generated client UUID before writing its audit event.
    await write_audit_log(
        db, atomic=True, interface="admin", tool_name="mcp_client_management",
        operation="create_client", status="success",
        client_id=client.id, organization_id=admin.organization_id,
        actor_user_id=admin.user_id,
        details={"client_name": client.name},
    )
    await db.commit()
    await db.refresh(client)
    return {
        "client_id": str(client.id), "name": client.name,
        "organization_id": str(client.organization_id),
        "api_key": raw_key,
        "message": "Copy this API key now. It cannot be retrieved again.",
    }


@router.get("/mcp-clients")
async def list_mcp_clients(
    admin: UserIdentity = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    clients = (await db.scalars(
        select(MCPClient).where(MCPClient.organization_id == admin.organization_id)
        .order_by(MCPClient.created_at.desc())
    )).all()
    result = []
    for client in clients:
        grants = (await db.scalars(select(DatasetAccess).where(DatasetAccess.client_id == client.id))).all()
        result.append({
            "id": str(client.id), "name": client.name,
            "description": client.description, "is_active": client.is_active,
            "created_at": client.created_at.isoformat(),
            "last_used_at": client.last_used_at.isoformat() if client.last_used_at else None,
            "permissions": [{
                "dataset_id": str(g.dataset_id), "can_read": g.can_read,
                "can_write": g.can_write, "can_approve": g.can_approve,
            } for g in grants],
        })
    return {"clients": result}


@router.get("/datasets")
async def list_organization_datasets(
    admin: UserIdentity = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    datasets = (await db.scalars(
        select(Dataset).where(Dataset.organization_id == admin.organization_id)
        .order_by(Dataset.created_at.desc())
    )).all()
    return {"datasets": [{
        "id": str(d.id), "filename": d.original_filename,
        "table_name": d.table_name, "row_count": d.row_count,
        "created_at": d.created_at.isoformat(),
    } for d in datasets]}


@router.post("/mcp-clients/{client_id}/datasets/{dataset_id}/permissions")
async def grant_dataset_permissions(
    client_id: str, dataset_id: str, request: DatasetPermissionRequest,
    admin: UserIdentity = Depends(require_admin), db: AsyncSession = Depends(get_db),
):
    client_uuid = _uuid(client_id, "client ID")
    dataset_uuid = _uuid(dataset_id, "dataset ID")
    client = await db.scalar(select(MCPClient).where(
        MCPClient.id == client_uuid,
        MCPClient.organization_id == admin.organization_id,
    ))
    dataset = await db.scalar(select(Dataset).where(
        Dataset.id == dataset_uuid,
        Dataset.organization_id == admin.organization_id,
    ))
    if client is None or dataset is None:
        raise HTTPException(status_code=404, detail="Client or dataset not found in your organization.")
    if not client.is_active:
        raise HTTPException(status_code=409, detail="Cannot grant permissions to a disabled client.")
    if (request.can_write or request.can_approve) and not request.can_read:
        raise HTTPException(status_code=400, detail="Write and approve permissions require read permission.")
    if not (request.can_read or request.can_write or request.can_approve):
        raise HTTPException(status_code=400, detail="Select at least one permission or revoke the grant.")
    # PostgreSQL upsert avoids duplicate-grant races on the unique
    # (client_id, dataset_id) constraint.
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    access_stmt = pg_insert(DatasetAccess).values(
        client_id=client_uuid, dataset_id=dataset_uuid,
        can_read=request.can_read, can_write=request.can_write,
        can_approve=request.can_approve,
    ).on_conflict_do_update(
        constraint="uq_dataset_access_client_dataset",
        set_={
            "can_read": request.can_read,
            "can_write": request.can_write,
            "can_approve": request.can_approve,
        },
    )
    await db.execute(access_stmt)
    await write_audit_log(
        db, atomic=True, interface="admin", tool_name="mcp_client_management",
        operation="grant_dataset_permissions", status="success",
        client_id=client_uuid, organization_id=admin.organization_id,
        dataset_id=dataset_uuid, actor_user_id=admin.user_id,
        details=request.model_dump(),
    )
    await db.commit()
    return {"success": True, "client_id": client_id, "dataset_id": dataset_id,
            **request.model_dump()}


@router.delete("/mcp-clients/{client_id}/datasets/{dataset_id}/permissions")
async def revoke_dataset_permissions(
    client_id: str, dataset_id: str,
    admin: UserIdentity = Depends(require_admin), db: AsyncSession = Depends(get_db),
):
    client_uuid = _uuid(client_id, "client ID")
    dataset_uuid = _uuid(dataset_id, "dataset ID")
    client = await db.scalar(select(MCPClient).where(
        MCPClient.id == client_uuid, MCPClient.organization_id == admin.organization_id
    ))
    dataset = await db.scalar(select(Dataset).where(
        Dataset.id == dataset_uuid, Dataset.organization_id == admin.organization_id
    ))
    if client is None or dataset is None:
        raise HTTPException(status_code=404, detail="Client or dataset not found in your organization.")
    access = await db.scalar(select(DatasetAccess).where(
        DatasetAccess.client_id == client_uuid, DatasetAccess.dataset_id == dataset_uuid
    ))
    if access is not None:
        await db.delete(access)
    await write_audit_log(
        db, atomic=True, interface="admin", tool_name="mcp_client_management",
        operation="revoke_dataset_permissions", status="success",
        client_id=client_uuid, organization_id=admin.organization_id,
        dataset_id=dataset_uuid, actor_user_id=admin.user_id,
    )
    await db.commit()
    return {"success": True, "message": "Dataset access revoked."}


@router.post("/mcp-clients/{client_id}/rotate-key")
async def rotate_mcp_client_key(
    client_id: str, admin: UserIdentity = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    client_uuid = _uuid(client_id, "client ID")
    client = await db.scalar(select(MCPClient).where(
        MCPClient.id == client_uuid, MCPClient.organization_id == admin.organization_id
    ))
    if client is None:
        raise HTTPException(status_code=404, detail="MCP client not found.")
    raw_key = generate_api_key()
    client.api_key_hash = hash_api_key(raw_key)
    await write_audit_log(
        db, atomic=True, interface="admin", tool_name="mcp_client_management",
        operation="rotate_api_key", status="success",
        client_id=client.id, organization_id=admin.organization_id,
        actor_user_id=admin.user_id,
    )
    await db.commit()
    return {"client_id": str(client.id), "api_key": raw_key,
            "message": "Previous key is invalid. Copy this key now; it cannot be retrieved again."}


@router.patch("/mcp-clients/{client_id}/status")
async def update_mcp_client_status(
    client_id: str, request: ClientStatusRequest,
    admin: UserIdentity = Depends(require_admin), db: AsyncSession = Depends(get_db),
):
    client_uuid = _uuid(client_id, "client ID")
    client = await db.scalar(select(MCPClient).where(
        MCPClient.id == client_uuid, MCPClient.organization_id == admin.organization_id
    ))
    if client is None:
        raise HTTPException(status_code=404, detail="MCP client not found.")
    client.is_active = request.is_active
    await write_audit_log(
        db, atomic=True, interface="admin", tool_name="mcp_client_management",
        operation="enable_client" if request.is_active else "disable_client",
        status="success", client_id=client.id,
        organization_id=admin.organization_id, actor_user_id=admin.user_id,
    )
    await db.commit()
    return {"success": True, "client_id": str(client.id), "is_active": client.is_active}


@router.get("/employees")
async def list_employees(
    admin: UserIdentity = Depends(require_admin), db: AsyncSession = Depends(get_db),
):
    users = (await db.scalars(select(AppUser).where(
        AppUser.organization_id == admin.organization_id
    ).order_by(AppUser.created_at.desc()))).all()
    return {"employees": [{
        "id": str(u.id), "email": u.email, "role": u.role,
        "is_active": u.is_active, "created_at": u.created_at.isoformat(),
    } for u in users]}


@router.patch("/employees/{employee_id}/status")
async def update_employee_status(
    employee_id: str, request: EmployeeStatusRequest,
    admin: UserIdentity = Depends(require_admin), db: AsyncSession = Depends(get_db),
):
    employee_uuid = _uuid(employee_id, "employee ID")
    employee = await db.scalar(select(AppUser).where(
        AppUser.id == employee_uuid, AppUser.organization_id == admin.organization_id
    ))
    if employee is None:
        raise HTTPException(status_code=404, detail="Employee not found in your organization.")
    if employee.id == admin.user_id and not request.is_active:
        raise HTTPException(status_code=400, detail="You cannot deactivate your own account.")
    employee.is_active = request.is_active
    await write_audit_log(
        db, atomic=True, interface="admin", tool_name="employee_management",
        operation="activate_employee" if request.is_active else "deactivate_employee",
        status="success", organization_id=admin.organization_id,
        actor_user_id=admin.user_id,
        details={"employee_id": str(employee.id), "email": employee.email},
    )
    await db.commit()
    return {"success": True, "employee_id": str(employee.id), "is_active": employee.is_active}
