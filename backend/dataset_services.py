import asyncio
import re
import uuid
from io import BytesIO

import pandas as pd
from sqlalchemy import inspect

from backend.database import engine
from backend.models import Dataset, DatasetAccess

TABLE_PATTERN = re.compile(r"dataset_[a-f0-9]{32}\Z")
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_UPLOAD_ROWS = 100_000
MAX_UPLOAD_COLUMNS = 100

RESERVED_COLUMNS = {
    "select", "from", "where", "table", "group", "order",
    "user", "limit", "primary", "references", "values",
}


def _normalize_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        raise ValueError("The dataset has no data rows.")
    if len(df) > MAX_UPLOAD_ROWS:
        raise ValueError("Dataset exceeds the 100,000 row limit.")
    if len(df.columns) > MAX_UPLOAD_COLUMNS:
        raise ValueError("Dataset exceeds the 100 column limit.")

    normalized = [
        re.sub(r"[^a-zA-Z0-9_]+", "_", str(col).strip().lower()).strip("_")
        for col in df.columns
    ]
    if any(not name for name in normalized):
        raise ValueError("Column names cannot be empty.")
    if len(set(normalized)) != len(normalized):
        raise ValueError("Column names must be unique after normalization.")
    if any(name in RESERVED_COLUMNS for name in normalized):
        raise ValueError("Rename reserved SQL column names and upload again.")

    df = df.copy()
    df.columns = normalized
    return df


async def import_dataframe(
    dataframe: pd.DataFrame,
    filename: str,
    db,
    owner_client_id=None,
    organization_id=None,
    owner_user_id=None,
) -> Dataset:
    df = await asyncio.to_thread(_normalize_dataframe, dataframe)
    dataset_id = uuid.uuid4()
    table_name = f"dataset_{dataset_id.hex}"

    if not TABLE_PATTERN.fullmatch(table_name):
        raise ValueError("Generated dataset table name is invalid.")

    try:
        async with engine.begin() as connection:
            await connection.run_sync(
                lambda sync_connection: df.to_sql(
                    name=table_name,
                    con=sync_connection,
                    if_exists="fail",
                    index=False,
                    chunksize=500,
                    method="multi",
                )
            )

        record = Dataset(
            id=dataset_id,
            table_name=table_name,
            original_filename=filename[:255],
            row_count=len(df),
            owner_client_id=owner_client_id,
            organization_id=organization_id,
            owner_user_id=owner_user_id,
        )
        db.add(record)
        await db.flush()

        if owner_client_id is not None:
            db.add(DatasetAccess(
                client_id=owner_client_id,
                dataset_id=dataset_id,
                can_read=True,
                can_write=True,
            ))

        await db.commit()
        await db.refresh(record)
        return record

    except Exception:
        await db.rollback()
        async with engine.begin() as connection:
            await connection.exec_driver_sql(f'DROP TABLE IF EXISTS "{table_name}"')
        raise


async def import_csv_file(
    file_bytes: bytes,
    filename: str,
    db,
    owner_client_id=None,
    organization_id=None,
    owner_user_id=None,
) -> Dataset:
    if not filename or not filename.lower().endswith(".csv"):
        raise ValueError("Upload only a CSV file.")
    if not file_bytes or len(file_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError("CSV file must be non-empty and at most 20 MB.")
    try:
        df = await asyncio.to_thread(pd.read_csv, BytesIO(file_bytes))
    except Exception as exc:
        raise ValueError("Could not parse the CSV file.") from exc

    return await import_dataframe(
        dataframe=df,
        filename=filename,
        db=db,
        owner_client_id=owner_client_id,
        organization_id=organization_id,
        owner_user_id=owner_user_id,
    )


async def import_json_records(
    records: list[dict],
    filename: str,
    db,
    owner_client_id=None,
    organization_id=None,
    owner_user_id=None,
) -> Dataset:
    if not isinstance(records, list) or not records:
        raise ValueError("records must be a non-empty list.")
    if len(records) > MAX_UPLOAD_ROWS:
        raise ValueError("Dataset exceeds the 100,000 row limit.")
    if not all(isinstance(row, dict) for row in records):
        raise ValueError("Every record must be a JSON object.")

    # Keep the first version deliberately tabular: nested JSON needs an
    # explicit schema rather than implicit database column conversion.
    for row in records:
        for value in row.values():
            if isinstance(value, (dict, list)):
                raise ValueError("Nested JSON values are not supported.")

    try:
        dataframe = await asyncio.to_thread(pd.DataFrame.from_records, records)
    except Exception as exc:
        raise ValueError("Could not convert JSON records to a table.") from exc

    return await import_dataframe(
        dataframe=dataframe,
        filename=filename,
        db=db,
        owner_client_id=owner_client_id,
        organization_id=organization_id,
        owner_user_id=owner_user_id,
    )


async def get_dataset(dataset_id: str, db) -> Dataset:
    try:
        parsed_id = uuid.UUID(str(dataset_id))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError("Invalid dataset ID.") from exc

    dataset = await db.get(Dataset, parsed_id)
    if dataset is None:
        raise ValueError("Dataset not found.")
    if not TABLE_PATTERN.fullmatch(dataset.table_name):
        raise ValueError("Invalid dataset table metadata.")
    return dataset


async def get_dataset_schema(dataset_id: str, db) -> dict:
    dataset = await get_dataset(dataset_id, db)

    def read_columns(sync_connection):
        inspector = inspect(sync_connection)
        if not inspector.has_table(dataset.table_name):
            raise ValueError("Dataset table does not exist.")
        return inspector.get_columns(dataset.table_name)

    async with engine.connect() as connection:
        columns = await connection.run_sync(read_columns)
    return {
        "dataset_id": str(dataset.id),
        "table_name": dataset.table_name,
        "columns": [
            {
                "name": col["name"],
                "type": str(col["type"]),
                "nullable": col.get("nullable", True),
            }
            for col in columns
        ],
    }
