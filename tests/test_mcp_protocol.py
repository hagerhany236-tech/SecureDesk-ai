"""The gateway really is an MCP server: discovery, calls, and a standalone stdio process."""
import asyncio
import os
import sys

from mcp import Client, StdioServerParameters

from app.db import SessionLocal
from app.mcp_gateway.client import MCPToolClient
from app.mcp_gateway.context import mint_context_token
from app.mcp_gateway.server import META_CONTEXT, get_server
from app.models import User


def _call(tool, args, meta=None):
    async def go():
        async with Client(get_server()) as c:
            return await c.call_tool(tool, args, meta=meta)

    return asyncio.run(go())


def test_tool_discovery_exposes_strict_schemas_without_identity_fields():
    tools = {t.name: t for t in MCPToolClient().list_tools()}
    assert set(tools) == {"create_ticket", "check_ticket_status", "search_assets", "update_ticket_status"}
    for t in tools.values():
        props = t.input_schema["properties"]
        assert t.input_schema.get("additionalProperties") is False
        assert not ({"tenant_id", "user_id", "role", "context", "confirmation_id"} & set(props))
    assert set(tools["create_ticket"].input_schema["required"]) == {"title", "description"}


def test_call_without_identity_context_is_rejected_over_the_protocol():
    r = _call("check_ticket_status", {})
    assert r.is_error and '"unauthenticated"' in r.content[0].text


def test_protocol_call_with_valid_context_and_with_extra_argument():
    with SessionLocal() as db:
        token = mint_context_token(db.query(User).filter_by(email="emp.eng@acme.com").one())
    ok = _call("search_assets", {"limit": 5}, meta={META_CONTEXT: token})
    assert not ok.is_error and "LAP-1001" in ok.content[0].text
    bad = _call("search_assets", {"tenant_id": 2}, meta={META_CONTEXT: token})
    assert bad.is_error and '"invalid_arguments"' in bad.content[0].text


def test_unknown_tool_over_protocol():
    with SessionLocal() as db:
        token = mint_context_token(db.query(User).filter_by(email="admin@acme.com").one())
    r = _call("rm_rf", {}, meta={META_CONTEXT: token})
    assert r.is_error and '"unknown_tool"' in r.content[0].text
    # without identity the request is refused before the tool name is even considered
    r = _call("rm_rf", {})
    assert r.is_error and '"unauthenticated"' in r.content[0].text


def test_server_runs_standalone_over_stdio():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    params = StdioServerParameters(command=sys.executable, args=["-m", "app.mcp_gateway.server"],
                                   env={**os.environ}, cwd=root)

    async def go():
        async with Client(params) as c:
            return [t.name for t in (await c.list_tools()).tools]

    assert sorted(asyncio.run(asyncio.wait_for(go(), 60))) == ["check_ticket_status", "create_ticket", "search_assets", "update_ticket_status"]
