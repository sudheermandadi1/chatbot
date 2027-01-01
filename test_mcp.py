import asyncio
import os
import httpx

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

MCP_URL = "http://localhost:8003/mcp"
API_KEY = "mcp_FUcUYV7zYu9Y2EMZDHFSk9odpjkYvwiXtbVIGRrwRQd6kB17"


async def main():

    if not API_KEY:
        raise ValueError("MCP_API_KEY is missing")

    headers = {
        "Authorization": f"Bearer {API_KEY}"
    }

    try:
        async with httpx.AsyncClient(
            headers=headers,
            timeout=30.0,
        ) as http_client:

            async with streamable_http_client(
                MCP_URL,
                http_client=http_client,
            ) as (read_stream, write_stream, get_session_id):

                async with ClientSession(
                    read_stream,
                    write_stream,
                ) as session:

                    await session.initialize()
                    print("MCP authentication successful!")

                    tools = await session.list_tools()

                    print("\nAvailable tools:")

                    for tool in tools.tools:
                        print(f"- {tool.name}")

                    print("\nTesting list_datasets...")

                    result = await session.call_tool(
                        "list_datasets",
                        arguments={},
                    )

                    print(result)

    except Exception as e:
        print(f"Error: {type(e).__name__}: {e}")


if __name__ == "__main__":
    asyncio.run(main())