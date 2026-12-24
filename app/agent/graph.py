"""LangGraph orchestration:  classify → (knowledge | write-tool proposal | read-tool | clarify) → END

* knowledge   : permission-aware RAG answer with citations (Week 2)
* write tool  : only a PROPOSAL is created; the user must confirm via POST /actions/{id}/confirm
* read tool   : executed through the MCP gateway (identity, role, validation and audit enforced there)
* clarify     : missing/invalid information → ask the user, nothing is executed
Confirmation lives in the database (not in graph state), so it survives restarts and can't be
skipped by crafting a chat message.
"""
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ..config import Settings
from ..llm import LLMClient
from ..mcp_gateway import gateway
from ..mcp_gateway.client import MCPToolClient
from ..mcp_gateway.gateway import GatewayError
from ..mcp_gateway.registry import TOOLS, describe_action
from ..models import User
from ..rag.embeddings import Embedder
from ..rag.service import _logged_llm_call, answer_question
from ..rag.vectorstore import VectorStore
from ..schemas import ChatResponse, PendingActionOut
from .prompts import ROUTER_SYSTEM_PROMPT
from .router import Intent, Route, parse_route

TOOL_FOR_INTENT = {
    Intent.CREATE_TICKET: "create_ticket",
    Intent.CHECK_TICKET: "check_ticket_status",
    Intent.UPDATE_TICKET: "update_ticket_status",
    Intent.SEARCH_ASSETS: "search_assets",
}


@dataclass
class AgentDeps:
    db: Session
    user: User
    store: VectorStore
    embedder: Embedder
    llm: LLMClient
    settings: Settings
    tools: MCPToolClient


class AgentState(TypedDict, total=False):
    question: str
    route: Route
    response: ChatResponse


def _clean_args(tool: str, args: dict) -> tuple[dict, list[str]]:
    """Keep only fields the tool declares (and drop nulls). Returns (clean_args, dropped_keys)."""
    allowed = set(TOOLS[tool].input_model.model_fields)
    clean = {k: v for k, v in args.items() if k in allowed and v is not None}
    dropped = sorted(k for k in args if k not in allowed)
    return clean, dropped


def _missing_fields_message(tool: str, err: ValidationError) -> str:
    fields = sorted({str(e["loc"][0]) for e in err.errors() if e["loc"]})
    what = {"create_ticket": "open a ticket", "check_ticket_status": "look up that ticket",
            "update_ticket_status": "change that ticket", "search_assets": "search the assets"}[tool]
    return f"I need a bit more detail to {what}. Please provide: {', '.join(fields)}."


def render_tool_result(tool: str, data: dict) -> str:
    if tool == "check_ticket_status":
        if "ticket" in data:
            t = data["ticket"]
            return f'{t["ticket_ref"]} — {t["status"]} (priority: {t["priority"]}). {t["title"]}'
        rows = data.get("tickets", [])
        if not rows:
            return "No tickets found."
        return "Recent tickets:\n" + "\n".join(f'- {t["ticket_ref"]} [{t["status"]}] {t["title"]}' for t in rows)
    if tool == "search_assets":
        rows = data.get("assets", [])
        if not rows:
            return "No matching assets found."
        return "Assets:\n" + "\n".join(
            f'- {a["asset_tag"]} ({a["asset_type"]}, {a["model"]}) — {a["status"]}'
            + (f', assigned to {a["assigned_to"]}' if a.get("assigned_to") else "")
            for a in rows
        )
    return "Done."


def build_graph(deps: AgentDeps):
    def classify(state: AgentState) -> AgentState:
        result = _logged_llm_call(deps.db, deps.user, deps.llm, ROUTER_SYSTEM_PROMPT, state["question"])
        route = parse_route(result.text) or Route(intent=Intent.KNOWLEDGE)  # safe default
        return {"route": route}

    def pick(state: AgentState) -> str:
        intent = state["route"].intent
        return {
            Intent.KNOWLEDGE: "knowledge",
            Intent.CREATE_TICKET: "propose_write",
            Intent.UPDATE_TICKET: "propose_write",
            Intent.CHECK_TICKET: "run_read",
            Intent.SEARCH_ASSETS: "run_read",
            Intent.CLARIFY: "clarify",
        }[intent]

    def knowledge(state: AgentState) -> AgentState:
        resp = answer_question(deps.db, deps.user, deps.store, deps.embedder, deps.llm, deps.settings,
                               state["question"])
        resp.intent = Intent.KNOWLEDGE.value
        return {"response": resp}

    def clarify(state: AgentState) -> AgentState:
        text = state["route"].clarification or "Could you give me a bit more detail about what you need?"
        return {"response": ChatResponse(type="clarification", answered=False, answer=text, intent=Intent.CLARIFY.value)}

    def propose_write(state: AgentState) -> AgentState:
        route = state["route"]
        tool = TOOL_FOR_INTENT[route.intent]
        args, dropped = _clean_args(tool, route.arguments)
        try:
            TOOLS[tool].input_model.model_validate(args)
        except ValidationError as e:
            return {"response": ChatResponse(type="clarification", answered=False,
                                             answer=_missing_fields_message(tool, e), intent=route.intent.value)}
        try:
            pa = gateway.propose(deps.db, deps.user, tool, args, note={"dropped_args": dropped} if dropped else None)
        except GatewayError as e:
            msg = {"forbidden": "You don't have permission to do that.", "not_found": "I couldn't find that ticket."}.get(
                e.code, "I couldn't prepare that action.")
            return {"response": ChatResponse(type="tool_error", answered=False, answer=msg, intent=route.intent.value)}
        return {"response": ChatResponse(
            type="confirmation_required", answered=False, intent=route.intent.value,
            answer="Please review and confirm this action: " + describe_action(tool, pa.arguments),
            pending_action=PendingActionOut(id=pa.id, tool=pa.tool, arguments=pa.arguments,
                                            summary=describe_action(tool, pa.arguments), expires_at=pa.expires_at),
        )}

    def run_read(state: AgentState) -> AgentState:
        route = state["route"]
        tool = TOOL_FOR_INTENT[route.intent]
        args, _ = _clean_args(tool, route.arguments)
        try:
            TOOLS[tool].input_model.model_validate(args)
        except ValidationError as e:
            return {"response": ChatResponse(type="clarification", answered=False,
                                             answer=_missing_fields_message(tool, e), intent=route.intent.value)}
        deps.db.rollback()  # end the request transaction before the MCP server opens its own session
        try:
            data = deps.tools.call(deps.user, tool, args)
        except GatewayError as e:
            msg = {"not_found": "I couldn't find that ticket.", "forbidden": "You don't have permission to do that."}.get(
                e.code, "I couldn't complete that request.")
            return {"response": ChatResponse(type="tool_error", answered=False, answer=msg, intent=route.intent.value)}
        return {"response": ChatResponse(type="tool_result", answered=True, answer=render_tool_result(tool, data),
                                         tool_result=data, intent=route.intent.value)}

    g = StateGraph(AgentState)
    g.add_node("classify", classify)
    g.add_node("knowledge", knowledge)
    g.add_node("clarify", clarify)
    g.add_node("propose_write", propose_write)
    g.add_node("run_read", run_read)
    g.add_edge(START, "classify")
    g.add_conditional_edges(
        "classify", pick,
        {"knowledge": "knowledge", "clarify": "clarify", "propose_write": "propose_write", "run_read": "run_read"},
    )
    for node in ("knowledge", "clarify", "propose_write", "run_read"):
        g.add_edge(node, END)
    return g.compile()


def run_agent(deps: AgentDeps, question: str) -> ChatResponse:
    out: dict[str, Any] = build_graph(deps).invoke({"question": question})
    return out["response"]
