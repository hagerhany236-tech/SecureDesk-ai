from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..mcp_gateway import gateway
from ..mcp_gateway.gateway import GatewayError
from ..mcp_gateway.registry import describe_action
from ..mcp_gateway.tools import ticket_ref, ticket_visibility_filter, PRIVILEGED
from ..models import Ticket, User
from ..rag.providers import get_tool_client
from ..schemas import ActionResultOut, PendingActionOut, ProposeActionRequest, TicketOut

router = APIRouter(tags=["actions"])


def _http(e: GatewayError) -> HTTPException:
    return HTTPException(e.status, {"code": e.code, "message": e.message})


@router.post("/actions", response_model=PendingActionOut, status_code=status.HTTP_201_CREATED)
def propose_action(body: ProposeActionRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Propose a write action directly (used by the UI forms and the evaluation harness — no LLM involved).
    It goes through exactly the same gateway rules as a chat proposal and still needs a separate confirmation."""
    try:
        pa = gateway.propose(db, user, body.tool, body.arguments)
    except GatewayError as e:
        raise _http(e)
    return PendingActionOut(id=pa.id, tool=pa.tool, arguments=pa.arguments,
                            summary=describe_action(pa.tool, pa.arguments), expires_at=pa.expires_at, status=pa.status)


@router.get("/actions/{action_id}", response_model=PendingActionOut)
def get_action(action_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    pa = gateway.get_pending(db, user, action_id)
    if pa is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Action not found")
    return PendingActionOut(id=pa.id, tool=pa.tool, arguments=pa.arguments,
                            summary=describe_action(pa.tool, pa.arguments), expires_at=pa.expires_at, status=pa.status)


@router.post("/actions/{action_id}/confirm", response_model=ActionResultOut)
def confirm_action(
    action_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    tools=Depends(get_tool_client),
):
    """The explicit user confirmation. The arguments come from the stored proposal — the caller
    cannot change them here — and the gateway re-checks everything before executing."""
    pa = gateway.get_pending(db, user, action_id)
    if pa is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Action not found")
    tool, args, pa_id = pa.tool, dict(pa.arguments), pa.id
    db.rollback()  # release the request transaction before the MCP server opens its own session
    try:
        result = tools.call(user, tool, args, confirmation_id=pa_id)
    except GatewayError as e:
        raise _http(e)
    return ActionResultOut(status="executed", tool=tool, result=result)


@router.post("/actions/{action_id}/cancel", response_model=PendingActionOut)
def cancel_action(action_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        pa = gateway.cancel(db, user, action_id)
    except GatewayError as e:
        raise _http(e)
    return PendingActionOut(id=pa.id, tool=pa.tool, arguments=pa.arguments,
                            summary=describe_action(pa.tool, pa.arguments), expires_at=pa.expires_at, status=pa.status)


@router.get("/tickets", response_model=list[TicketOut])
def list_tickets(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Employees: their own tickets. IT staff and admins: every ticket in the tenant."""
    rows = db.scalars(select(Ticket).where(ticket_visibility_filter(user)).order_by(Ticket.id.desc()).limit(200)).all()
    privileged = user.role in PRIVILEGED
    return [
        TicketOut(ticket_ref=ticket_ref(user.tenant.slug, t.id), title=t.title, status=t.status,
                  priority=t.priority, created_at=t.created_at, requester=t.requester.email if privileged else None)
        for t in rows
    ]
