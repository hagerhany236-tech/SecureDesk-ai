"""MCP server exposing the gateway's tools over the Model Context Protocol.

Identity is NOT a tool argument: the caller passes the signed context token (and, for write
tools, the confirmation id) in the request `_meta`, which is never part of the tool schema that an
LLM could see or fill in. Run standalone over stdio with:  python -m app.mcp_gateway.server
"""
import json
from functools import lru_cache

from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from ..db import SessionLocal
from . import gateway
from .registry import TOOLS

META_CONTEXT = "securedesk_context"
META_CONFIRMATION = "securedesk_confirmation"


def _result(payload: dict, is_error: bool) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload, default=str))], is_error=is_error)


def build_server(session_factory=SessionLocal) -> Server:
    async def on_list_tools(ctx, params) -> ListToolsResult:
        return ListToolsResult(
            tools=[
                Tool(name=s.name, description=s.description, input_schema=s.input_model.model_json_schema())
                for s in TOOLS.values()
            ]
        )

    async def on_call_tool(ctx, params) -> CallToolResult:
        meta = ctx.meta or {}
        with session_factory() as db:
            try:
                data = gateway.execute(
                    db,
                    str(meta.get(META_CONTEXT) or ""),
                    params.name,
                    params.arguments or {},
                    meta.get(META_CONFIRMATION),
                )
            except gateway.GatewayError as e:
                return _result({"ok": False, "error": {"code": e.code, "message": e.message, "status": e.status}}, True)
        return _result({"ok": True, "data": data}, False)

    return Server("securedesk-gateway", on_list_tools=on_list_tools, on_call_tool=on_call_tool)


@lru_cache
def get_server() -> Server:
    return build_server()


async def _amain() -> None:
    from mcp.server.stdio import stdio_server

    server = build_server()
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    import anyio

    anyio.run(_amain)
