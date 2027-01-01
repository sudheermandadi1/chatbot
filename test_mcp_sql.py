
import os
import json
import asyncio
import httpx

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


# =========================================================
# CONFIGURATION
# =========================================================

API_URL = "http://localhost:8000"
MCP_URL = "http://localhost:8003/mcp"

API_KEY = "mcp_FUcUYV7zYu9Y2EMZDHFSk9odpjkYvwiXtbVIGRrwRQd6kB17"

CSV_FILE = (
    r"C:\Users\sudhe\projects\gen_ai\chatbot\data\customers.csv"
)


# =========================================================
# STEP 1: UPLOAD CSV THROUGH REST API
# =========================================================

def upload_dataset():

    print("\n" + "=" * 60)
    print("STEP 1: UPLOAD DATASET THROUGH REST API")
    print("=" * 60)

    if not os.path.exists(CSV_FILE):
        raise FileNotFoundError(
            f"CSV file not found: {CSV_FILE}"
        )

    headers = {
        "Authorization": f"Bearer {API_KEY}"
    }

    with open(CSV_FILE, "rb") as file:

        response = httpx.post(
            f"{API_URL}/api/v1/datasets/upload",
            headers=headers,
            files={
                "file": (
                    os.path.basename(CSV_FILE),
                    file,
                    "text/csv",
                )
            },
            timeout=120,
        )

    print("Upload status:", response.status_code)

    if response.is_error:
        print("Upload failed:", response.text)
        response.raise_for_status()

    dataset = response.json()

    print("\nUpload successful!")
    print(json.dumps(dataset, indent=4))

    return dataset["dataset_id"]


# =========================================================
# STEP 2: CONNECT TO MCP SERVER
# =========================================================

async def test_mcp(dataset_id):

    print("\n" + "=" * 60)
    print("STEP 2: CONNECT TO MCP SERVER")
    print("=" * 60)

    headers = {
        "Authorization": f"Bearer {API_KEY}"
    }

    async with httpx.AsyncClient(
        headers=headers,
        timeout=30.0,
    ) as http_client:

        async with streamable_http_client(
            MCP_URL,
            http_client=http_client,
        ) as (
            read_stream,
            write_stream,
            get_session_id,
        ):

            async with ClientSession(
                read_stream,
                write_stream,
            ) as session:

                await session.initialize()

                print("MCP authentication successful!")

                # =================================================
                # STEP 3: DISCOVER AVAILABLE TOOLS
                # =================================================

                print("\n" + "=" * 60)
                print("STEP 3: DISCOVER MCP TOOLS")
                print("=" * 60)

                tools_result = await session.list_tools()

                for tool in tools_result.tools:
                    print(f"\nTool: {tool.name}")
                    print(f"Description: {tool.description}")

                # =================================================
                # STEP 4: LIST DATASETS
                # =================================================

                print("\n" + "=" * 60)
                print("STEP 4: LIST DATASETS")
                print("=" * 60)

                result = await session.call_tool(
                    "list_datasets",
                    arguments={},
                )

                print_tool_result(result)

                if result.isError:
                    raise RuntimeError(
                        "list_datasets failed"
                    )

                # =================================================
                # STEP 5: GET DATASET SCHEMA
                # =================================================

                print("\n" + "=" * 60)
                print("STEP 5: GET DATASET SCHEMA")
                print("=" * 60)

                schema_result = await session.call_tool(
                    "get_dataset_schema",
                    arguments={
                        "dataset_id": dataset_id,
                    },
                )

                print_tool_result(schema_result)

                if schema_result.isError:
                    raise RuntimeError(
                        "get_dataset_schema failed"
                    )

                # =================================================
                # STEP 6: EXECUTE SQL QUERIES
                # =================================================

                print("\n" + "=" * 60)
                print("STEP 6: EXECUTE SQL QUERIES")
                print("=" * 60)

                table_name = (
                    f"dataset_{dataset_id.replace('-', '')}"
                )

                sql_queries = [

                    (
                        "Retrieve first 5 records",
                        f"""
                        SELECT *
                        FROM {table_name}
                        LIMIT 5
                        """
                    ),

                    (
                        "Calculate total sales",
                        f"""
                        SELECT
                            SUM(total_amount) AS total_sales
                        FROM {table_name}
                        """
                    ),

                    (
                        "Sales by city",
                        f"""
                        SELECT
                            city,
                            SUM(total_amount) AS total_sales
                        FROM {table_name}
                        GROUP BY city
                        ORDER BY total_sales DESC
                        """
                    ),

                ]

                for description, sql in sql_queries:

                    print("\n" + "-" * 60)
                    print(description)
                    print("-" * 60)

                    print("SQL:")
                    print(sql.strip())

                    result = await session.call_tool(
                        "query_dataset_records",
                        arguments={
                            "dataset_id": dataset_id,
                            "sql": sql,
                        },
                    )

                    print("\nQuery result:")

                    print_tool_result(result)

                    if result.isError:
                        print("Query failed!")
                    else:
                        print("Query executed successfully!")

                print("\n" + "=" * 60)
                print("ALL TESTS COMPLETED")
                print("=" * 60)


# =========================================================
# HELPER: PRINT MCP TOOL RESULTS
# =========================================================

def print_tool_result(result):

    structured = getattr(
        result,
        "structuredContent",
        None,
    )

    if structured is None:
        structured = getattr(
            result,
            "structured_content",
            None,
        )

    if structured is not None:
        print(json.dumps(structured, indent=4, default=str))
        return

    for block in result.content:

        if hasattr(block, "text"):
            try:
                parsed = json.loads(block.text)
                print(json.dumps(parsed, indent=4))
            except (json.JSONDecodeError, TypeError):
                print(block.text)
        else:
            print(block)


# =========================================================
# MAIN
# =========================================================

async def main():

    if not API_KEY:
        raise ValueError(
            "MCP_API_KEY environment variable is missing."
        )

    # Upload CSV through REST API
    dataset_id = upload_dataset()

    # Test MCP using the newly uploaded dataset
    await test_mcp(dataset_id)


if __name__ == "__main__":
    asyncio.run(main())
