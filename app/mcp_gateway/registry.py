from dataclasses import dataclass
from typing import Callable

from pydantic import BaseModel

from ..enums import Role
from .schemas import AssetSearchInput, CreateTicketInput, TicketStatusInput, UpdateTicketStatusInput
from .tools import precheck_update_ticket_status

ALL_ROLES = frozenset(r.value for r in Role)
STAFF_ROLES = frozenset({Role.IT_STAFF.value, Role.ADMIN.value})


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    write: bool                 # write tools always require a confirmed, single-use pending action
    roles: frozenset[str]       # tool-level role scope (row-level scoping happens inside the tool)
    precheck: Callable | None = None  # optional proposal-time validation (e.g. "does this ticket exist?")


TOOLS: dict[str, ToolSpec] = {
    "create_ticket": ToolSpec(
        name="create_ticket",
        description="Open a support ticket for the current user. Requires explicit user confirmation.",
        input_model=CreateTicketInput,
        write=True,
        roles=ALL_ROLES,
    ),
    "check_ticket_status": ToolSpec(
        name="check_ticket_status",
        description="Look up one ticket by reference, or list recent tickets. Employees only see their own tickets.",
        input_model=TicketStatusInput,
        write=False,
        roles=ALL_ROLES,
    ),
    "search_assets": ToolSpec(
        name="search_assets",
        description="Search the IT asset inventory. Employees only see assets assigned to them.",
        input_model=AssetSearchInput,
        write=False,
        roles=ALL_ROLES,
    ),
    "update_ticket_status": ToolSpec(
        name="update_ticket_status",
        description="Change a ticket's status (open, in_progress, resolved, closed). IT staff and admins only. "
                    "Requires explicit user confirmation.",
        input_model=UpdateTicketStatusInput,
        write=True,
        roles=STAFF_ROLES,
        precheck=precheck_update_ticket_status,
    ),
}


def describe_action(tool: str, args: dict) -> str:
    """Human-readable summary shown on the confirmation card."""
    if tool == "create_ticket":
        return f'Create a {args.get("priority", "medium")}-priority support ticket: "{args.get("title", "")}"'
    if tool == "update_ticket_status":
        return f'Change the status of ticket {args.get("ticket_ref", "")} to "{args.get("status", "")}"'
    return f"Run {tool}"
