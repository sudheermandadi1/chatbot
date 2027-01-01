import logging
import json
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dataset_services import (
    MAX_UPLOAD_BYTES,
    get_dataset,
    import_csv_file,
    import_json_records,
)
from backend.models import Dataset
from backend.security.auth import ClientIdentity, get_current_client
from backend.governance.audit_service import write_audit_log
from backend.governance.authorization import list_authorized_datasets, get_authorized_dataset

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["external data ingestion"])


class JSONDatasetRequest(BaseModel):
    filename: str = Field(default="records.json", min_length=1, max_length=255)
    records: list[dict] = Field(min_length=1)



def _dataset_response(dataset: Dataset) -> dict:
    return {
        "dataset_id": str(dataset.id),
        "filename": dataset.original_filename,
        "row_count": dataset.row_count,
        "created_at": dataset.created_at.isoformat(),
    }


@router.post("/datasets/upload", status_code=201)
async def upload_csv_for_client(
    file: UploadFile = File(...),
    client: ClientIdentity = Depends(get_current_client),
    db: AsyncSession = Depends(get_db),
):
    filename = file.filename or ""
    if not filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Upload a CSV file.")

    try:
        content = await file.read(MAX_UPLOAD_BYTES + 1)
        if not content:
            raise HTTPException(status_code=400, detail="The uploaded file is empty.")
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="CSV file exceeds the 20 MB limit.")

        dataset = await import_csv_file(
            file_bytes=content,
            filename=filename,
            db=db,
            owner_client_id=client.client_id,
            organization_id=client.organization_id,
        )
        await write_audit_log(
            db,
            interface="http",
            tool_name="upload_csv",
            operation="create_dataset",
            status="success",
            client_id=client.client_id,
            organization_id=client.organization_id,
            dataset_id=dataset.id,
            details={"row_count": dataset.row_count},
        )
        return _dataset_response(dataset)

    except HTTPException:
        raise
    except ValueError as exc:
        await db.rollback()
        await write_audit_log(
            db, interface="http", tool_name="upload_csv",
            operation="create_dataset", status="rejected",
            client_id=client.client_id, organization_id=client.organization_id,
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        await db.rollback()
        logger.exception("External CSV ingestion failed")
        await write_audit_log(
            db, interface="http", tool_name="upload_csv",
            operation="create_dataset", status="failed",
            client_id=client.client_id, organization_id=client.organization_id,
        )
        raise HTTPException(status_code=500, detail="Could not import the CSV dataset.") from exc
    finally:
        await file.close()


@router.post("/datasets/json", status_code=201)
async def upload_json_records(
    http_request: Request,
    client: ClientIdentity = Depends(get_current_client),
    db: AsyncSession = Depends(get_db),
):
    try:
        body = bytearray()
        async for chunk in http_request.stream():
            if len(body) + len(chunk) > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="JSON request exceeds the 20 MB limit.")
            body.extend(chunk)
        if not body:
            raise HTTPException(status_code=400, detail="Request body is empty.")
        try:
            payload = JSONDatasetRequest(**json.loads(body))
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON dataset request.") from exc

        dataset = await import_json_records(
            records=payload.records,
            filename=payload.filename,
            db=db,
            owner_client_id=client.client_id,
            organization_id=client.organization_id,
        )
        await write_audit_log(
            db, interface="http", tool_name="upload_json",
            operation="create_dataset", status="success",
            client_id=client.client_id, organization_id=client.organization_id,
            dataset_id=dataset.id, details={"row_count": dataset.row_count},
        )
        return _dataset_response(dataset)
    except HTTPException:
        raise
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        await db.rollback()
        logger.exception("External JSON ingestion failed")
        raise HTTPException(status_code=500, detail="Could not import JSON records.") from exc


@router.get("/datasets")
async def get_client_datasets(
    client: ClientIdentity = Depends(get_current_client),
    db: AsyncSession = Depends(get_db),
):
    datasets = await list_authorized_datasets(client.client_id, client.organization_id, db)
    return {"datasets": [_dataset_response(dataset) for dataset in datasets]}


@router.get("/datasets/{dataset_id}")
async def get_client_dataset(
    dataset_id: str,
    client: ClientIdentity = Depends(get_current_client),
    db: AsyncSession = Depends(get_db),
):
    try:
        dataset = await get_authorized_dataset(
            client.client_id, client.organization_id, dataset_id, db, "read"
        )
        return _dataset_response(dataset)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
