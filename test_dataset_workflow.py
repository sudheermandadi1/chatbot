import os
import json
import asyncio
import httpx

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

API_URL = "http://localhost:8000"
MCP_URL = "http://localhost:8003/mcp"

API_KEY = "mcp_FUcUYV7zYu9Y2EMZDHFSk9odpjkYvwiXtbVIGRrwRQd6kB17"

CSV_FILE = r"C:\Users\sudhe\projects\gen_ai\chatbot\data\customers.csv"


# --------------------------------------------------
# STEP 1: UPLOAD CSV THROUGH REST API
# --------------------------------------------------

def upload_dataset():

    print("\n1. Uploading CSV through REST API...")

    if not os.path.exists(CSV_FILE):
        raise FileNotFoundError(CSV_FILE)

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
        print(response.text)
        response.raise_for_status()

    dataset = response.json()

    print("Upload successful!")
    print(json.dumps(dataset, indent=4))

    return dataset["dataset_id"]


# --------------------------------------------------
# STEP 2: CONNECT TO MCP
# --------------------------------------------------

async def test_mcp(dataset_id):

    print("\n2. Connecting to MCP server...")

    headers = {
        "Authorization": f"Bearer {API_KEY}"
    }

    async with httpx.AsyncClient(
        headers=headers,
        timeout=30,
    ) as http_client:

        async with streamable_http_client(
            MCP_URL,
            http_client=http_client,
        ) as (read_stream, write_stream, _):

            async with ClientSession(
                read_stream,
                write_stream,
            ) as session:

                await session.initialize()

                print("MCP authentication successful!")

                # ----------------------------------
                # STEP 3: LIST DATASETS
                # ----------------------------------

                print("\n3. Calling list_datasets...")

                result = await session.call_tool(
                    "list_datasets",
                    arguments={},
                )

                print(result)

                # ----------------------------------
                # STEP 4: GET DATASET SCHEMA
                # ----------------------------------

                print("\n4. Calling get_dataset_schema...")

                schema = await session.call_tool(
                    "get_dataset_schema",
                    arguments={
                        "dataset_id": dataset_id
                    },
                )

                print(schema)

                # ----------------------------------
                # STEP 5: QUERY DATASET
                # ----------------------------------

                print("\n5. Calling query_dataset_records...")

                # Inspect the tool schema first.
                tools = await session.list_tools()

                query_tool = next(
                    (
                        tool for tool in tools.tools
                        if tool.name == "query_dataset_records"
                    ),
                    None,
                )

                if query_tool:
                    print("\nQuery tool input schema:")
                    print(json.dumps(
                        query_tool.inputSchema,
                        indent=4,
                    ))

                print(
                    "\nUse the displayed schema to construct "
                    "the query_dataset_records arguments."
                )


# --------------------------------------------------
# MAIN
# --------------------------------------------------

async def main():

    if not API_KEY:
        raise ValueError("MCP_API_KEY environment variable is missing.")

    # Upload through REST
    dataset_id = upload_dataset()

    # Test MCP with the newly created dataset
    await test_mcp(dataset_id)


if __name__ == "__main__":
    asyncio.run(main())