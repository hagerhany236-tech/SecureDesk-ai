"""Orchestrator-side MCP client. Talks the real MCP protocol to the gateway's MCP server
(in-process transport; the same server also runs over stdio)."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

from mcp import Client

from ..models import User
from .context import mint_context_token
from .gateway import GatewayError
from .server import META_CONFIRMATION, META_CONTEXT, get_server


def _run(coro):
    """Run a coroutine from sync code (FastAPI sync endpoints run in worker threads)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:  # called from inside a running loop
        return pool.submit(asyncio.run, coro).result()


class MCPToolClient:
    def __init__(self, server=None):
        self._server = server or get_server()

    async def _acall(self, tool: str, args: dict, meta: dict):
        async with Client(self._server) as client:
            return await client.call_tool(tool, args, meta=meta)

    async def _alist(self):
        async with Client(self._server) as client:
            return await client.list_tools()

    def list_tools(self):
        return _run(self._alist()).tools

    def call(self, user: User, tool: str, args: dict, confirmation_id: str | None = None) -> dict:
        meta = {META_CONTEXT: mint_context_token(user)}
        if confirmation_id:
            meta[META_CONFIRMATION] = confirmation_id
        result = _run(self._acall(tool, args, meta))
        text = result.content[0].text if result.content else ""
        try:
            payload = json.loads(text)
        except ValueError:  # protocol-level error (e.g. malformed request), not produced by the gateway
            raise GatewayError("tool_failed", "The tool call failed", 502)
        if payload.get("ok"):
            return payload["data"]
        err = payload.get("error") or {}
        raise GatewayError(err.get("code", "tool_failed"), err.get("message", "The tool call failed"), err.get("status", 500))
