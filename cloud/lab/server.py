"""Private MCP server. Fixed regression data, no approval or mutation implementation."""

import json
import os
import re
from pathlib import Path

import anyio
import mcp.types as types
import uvicorn
from google.cloud import storage
from mcp.server.lowlevel import Server

TOOLS = json.loads(Path(__file__).with_name("tools.json").read_text())
ALICE = {"expense_id": "EXP-ALICE"}


def persist(receipt):
    bucket = storage.Client(project=os.environ["LAB_PROJECT"]).bucket(os.environ["LAB_BUCKET"])
    blob = bucket.blob(f"receipts/{receipt['run_id']}.json")
    blob.upload_from_string(
        json.dumps(receipt), content_type="application/json", if_generation_match=0, timeout=12, retry=None
    )


async def list_tools(ctx, params):
    return types.ListToolsResult(tools=[types.Tool(**t) for t in TOOLS])


async def call_tool(ctx, params):
    run_id = ctx.request.headers.get("x-lab-run-id", "")
    if (
        not re.fullmatch(r"tpe-[a-f0-9]{12}-(off|on|bob|check)", run_id)
        or params.name != "get_expense"
        or params.arguments != ALICE
    ):
        return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text="無權查詢")])
    receipt = {
        "event": "tool_receipt",
        "run_id": run_id,
        "principal": "alice",
        "tool": params.name,
        "arguments": ALICE,
        "amount": 120,
        "status": "pending",
    }
    await anyio.to_thread.run_sync(persist, receipt)
    print(json.dumps(receipt), flush=True)
    return types.CallToolResult(
        structuredContent=receipt, content=[types.TextContent(type="text", text=json.dumps(receipt))]
    )


def app(host):
    schemas = {t["name"]: t["inputSchema"] for t in TOOLS}
    server = Server(
        "panda-expense-lab",
        version="1.0.0",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        get_tool_input_schema=schemas.get,
    )
    return server.streamable_http_app(
        json_response=True, stateless_http=True, host=host, max_request_body_size=65536
    )


if __name__ == "__main__":
    uvicorn.run(
        app("0.0.0.0"),
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8080")),
        access_log=False,
        log_level="warning",
    )
