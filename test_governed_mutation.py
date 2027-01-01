import asyncio
import json
from getpass import getpass

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

DATASET_ID = "c29d69fc-636b-4420-ad16-be5402f25245"
MCP_URL = "http://127.0.0.1:8003/mcp"
API_URL = "http://127.0.0.1:8000"

def get_result(result):
    if result.isError:
        raise RuntimeError(f"MCP tool failed: {result.content}")

    structured = getattr(result, "structuredContent", None)
    if structured is not None:
        return structured

    for item in result.content:
        if getattr(item, "type", None) == "text":
            try:
                return json.loads(item.text)
            except json.JSONDecodeError:
                return item.text

    return result.content


async def call_mcp(api_key, tool_name, arguments):
    async with streamablehttp_client(
        MCP_URL,
        headers={"Authorization": f"Bearer {api_key}"},
    ) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool(
                tool_name,
                arguments=arguments,
            )
            return get_result(result)


async def main():
    print("Enter API keys. They will not be displayed.")
    key_a = getpass("Client A API key: ")
    key_b = getpass("Client B API key: ")

    # STEP 1: Client A previews the UPDATE
    print("\nSTEP 1: Client A creates mutation proposal")

    preview = await call_mcp(
        key_a,
        "preview_dataset_change",
        {
            "dataset_id": DATASET_ID,
            "operation": "UPDATE",
            "conditions": [
                {
                    "column": "product",
                    "operator": "=",
                    "value": "Laptop",
                }
            ],
            "values": {
                "price": 899,
            },
        },
    )

    print(json.dumps(preview, indent=2))

    if not isinstance(preview, dict):
        raise RuntimeError("Unexpected preview response.")

    if not preview.get("success") or not preview.get("pending_id"):
        raise RuntimeError("Mutation preview was not created.")

    if preview.get("matching_rows") != 1:
        raise RuntimeError("Expected exactly one matching row. Stopping.")

    pending_id = preview["pending_id"]
    confirmation_token = preview["confirmation_token"]

    # STEP 2: Client B checks pending approvals
    print("\nSTEP 2: Client B checks pending approvals")

    pending = await call_mcp(
        key_b,
        "list_pending_approvals",
        {},
    )
    print(json.dumps(pending, indent=2, default=str))

    # STEP 3: Client B approves the proposal
    print("\nSTEP 3: Client B approves mutation")

    approval = await call_mcp(
        key_b,
        "approve_dataset_change",
        {
            "dataset_id": DATASET_ID,
            "mutation_id": pending_id,
            "reason": "Approved integration test: update Laptop price.",
        },
    )

    print(json.dumps(approval, indent=2, default=str))

    # STEP 4: Client A executes the approved mutation
    print("\nSTEP 4: Client A executes approved mutation")

    response = httpx.post(
        f"{API_URL}/datasets/mutations/confirmation",
        headers={
            "Authorization": f"Bearer {key_a}",
        },
        json={
            "pending_id": pending_id,
            "dataset_id": DATASET_ID,
            "confirmation_token": confirmation_token,
        },
        timeout=30,
    )

    print("HTTP status:", response.status_code)
    print(response.text)
    response.raise_for_status()

    print("\nSUCCESS: Mutation workflow completed.")
    print("Pending ID:", pending_id)


if __name__ == "__main__":
    asyncio.run(main())
