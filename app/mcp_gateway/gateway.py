"""The MCP gateway: every tool call passes through here, in this order:

  1. identity      – signed context token → active user (tenant & role come from the DB row)
  2. tool exists   – unknown tools are denied
  3. role scope    – tool-level role check
  4. arguments     – strict Pydantic validation (extra fields forbidden)
  5. confirmation  – write tools need a single-use pending action that matches user, tool and
                     the exact arguments, and has not expired
  6. execution     – inside one transaction together with the success audit event
  7. audit         – EVERY outcome (success, denied, invalid, error) is recorded
"""
import hashlib
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from pydantic import ValidationError
from sqlalchemy import update
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..models import PendingAction, User
from .context import verify_context_token
from .registry import TOOLS, ToolSpec, describe_action
from .tools import IMPLEMENTATIONS, ToolNotFound

log = logging.getLogger("securedesk.gateway")

CONFIRMATION_TTL = timedelta(minutes=10)

_OUTCOME = {
    "unauthenticated": "denied",
    "forbidden": "denied",
    "unknown_tool": "denied",
    "confirmation_required": "denied",
    "confirmation_invalid": "denied",
    "invalid_arguments": "invalid",
    "invalid_request": "invalid",
    "not_found": "not_found",
    "tool_failed": "error",
}


class GatewayError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def args_hash(normalized_args: dict) -> str:
    blob = json.dumps(normalized_args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def _fail(
    db: Session,
    *,
    code: str,
    message: str,
    status: int,
    event_type: str,
    tool: str | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    reason: str | None = None,
    resource: str | None = None,
    extra: dict | None = None,
):
    db.rollback()  # discard any half-done work, then log the failure in a clean transaction
    record_audit(
        db,
        event_type=event_type,
        outcome=_OUTCOME.get(code, "denied"),
        tenant_id=tenant_id,
        user_id=user_id,
        tool=tool,
        resource=resource,
        details={"code": code, "reason": reason or code, **(extra or {})},
        commit=True,
    )
    raise GatewayError(code, message, status)


def _validate(db: Session, spec: ToolSpec, raw_args: dict, *, event_type: str, user: User):
    uid, tid = user.id, user.tenant_id
    try:
        return spec.input_model.model_validate(raw_args or {})
    except ValidationError as e:
        # field names + error types only: never echo the submitted values back or into the log
        fields = sorted({".".join(str(p) for p in err["loc"]) or "?" for err in e.errors()})
        types = sorted({err["type"] for err in e.errors()})
        _fail(
            db, code="invalid_arguments", status=422, event_type=event_type, tool=spec.name,
            user_id=uid, tenant_id=tid, reason="validation_error",
            message="Invalid arguments for " + spec.name + ": " + ", ".join(fields),
            extra={"fields": fields, "error_types": types},
        )


# ----------------------------------------------------------------------------- propose
def propose(db: Session, user: User, tool_name: str, raw_args: dict, *, note: dict | None = None) -> PendingAction:
    """Create a pending action for a write tool. Nothing is executed here."""
    uid, tid = user.id, user.tenant_id
    spec = TOOLS.get(tool_name)
    if spec is None:
        _fail(db, code="unknown_tool", message="Unknown tool", status=404, event_type="tool.propose",
              tool=tool_name[:50], user_id=uid, tenant_id=tid)
    if not spec.write:
        _fail(db, code="invalid_request", message="This tool does not need confirmation", status=400,
              event_type="tool.propose", tool=tool_name, user_id=uid, tenant_id=tid)
    if user.role not in spec.roles:
        _fail(db, code="forbidden", message="Your role cannot use this tool", status=403,
              event_type="tool.propose", tool=tool_name, user_id=uid, tenant_id=tid, reason="role_not_allowed")
    args = _validate(db, spec, raw_args, event_type="tool.propose", user=user)
    normalized = args.model_dump(mode="json")
    if spec.precheck is not None:
        try:
            spec.precheck(db, user, args)
        except ToolNotFound:
            _fail(db, code="not_found", message="Not found", status=404, event_type="tool.propose",
                  tool=tool_name, user_id=uid, tenant_id=tid, reason="not_found_or_not_visible")

    now = _now()
    pa = PendingAction(
        id=str(uuid.uuid4()),
        tenant_id=tid,
        user_id=uid,
        tool=tool_name,
        arguments=normalized,
        args_hash=args_hash(normalized),
        status="pending",
        created_at=now,
        expires_at=now + CONFIRMATION_TTL,
    )
    db.add(pa)
    record_audit(
        db, event_type="tool.propose", outcome="success", tenant_id=tid, user_id=uid, tool=tool_name,
        resource=f"action:{pa.id}",
        details={"summary": describe_action(tool_name, normalized)[:200], **(note or {})},
    )
    db.commit()
    return pa


def get_pending(db: Session, user: User, action_id: str) -> PendingAction | None:
    pa = db.get(PendingAction, action_id)
    if pa is None or pa.user_id != user.id or pa.tenant_id != user.tenant_id:
        return None
    return pa


def cancel(db: Session, user: User, action_id: str) -> PendingAction:
    pa = get_pending(db, user, action_id)
    if pa is None or pa.status != "pending":
        _fail(db, code="not_found", message="No pending action found", status=404, event_type="action.cancel",
              user_id=user.id, tenant_id=user.tenant_id, resource=f"action:{action_id[:36]}")
    pa.status = "cancelled"
    pa.resolved_at = _now()
    record_audit(db, event_type="action.cancel", outcome="success", tenant_id=user.tenant_id, user_id=user.id,
                 tool=pa.tool, resource=f"action:{pa.id}")
    db.commit()
    return pa


# ----------------------------------------------------------------------------- execute
def _check_confirmation(db: Session, user: User, spec: ToolSpec, normalized: dict, confirmation_id: str | None):
    common = dict(event_type="tool.execute", tool=spec.name, user_id=user.id, tenant_id=user.tenant_id)
    if not confirmation_id:
        _fail(db, code="confirmation_required", status=409, reason="missing_confirmation",
              message="This action needs explicit user confirmation", **common)

    generic = "The confirmation is invalid, expired, already used, or does not match this request"
    resource = f"action:{str(confirmation_id)[:36]}"
    pa = db.get(PendingAction, str(confirmation_id)[:36])
    reason = None
    if pa is None:
        reason = "confirmation_not_found"
    elif pa.tenant_id != user.tenant_id or pa.user_id != user.id:
        reason = "confirmation_belongs_to_someone_else"
    elif pa.tool != spec.name:
        reason = "tool_mismatch"
    elif pa.status != "pending":
        reason = f"confirmation_{pa.status}"
    elif _aware(pa.expires_at) <= _now():
        reason = "confirmation_expired"
    elif pa.args_hash != args_hash(normalized):
        reason = "arguments_changed_after_confirmation"
    if reason:
        _fail(db, code="confirmation_invalid", status=409, reason=reason, message=generic, resource=resource, **common)
    return pa


def execute(
    db: Session, context_token: str, tool_name: str, raw_args: dict, confirmation_id: str | None = None
) -> dict:
    # 1. identity ------------------------------------------------------------------
    try:
        user_id, token_tenant = verify_context_token(context_token)
    except (jwt.PyJWTError, ValueError, TypeError):
        _fail(db, code="unauthenticated", message="Invalid or missing identity context", status=401,
              event_type="tool.execute", tool=str(tool_name)[:50], reason="bad_context_token")
    user = db.get(User, user_id)
    if user is None or not user.is_active or user.tenant_id != token_tenant:
        _fail(db, code="unauthenticated", message="Invalid or missing identity context", status=401,
              event_type="tool.execute", tool=str(tool_name)[:50], reason="user_inactive_or_tenant_mismatch")
    uid, tid = user.id, user.tenant_id

    # 2. tool exists ---------------------------------------------------------------
    spec = TOOLS.get(tool_name)
    if spec is None:
        _fail(db, code="unknown_tool", message="Unknown tool", status=404, event_type="tool.execute",
              tool=str(tool_name)[:50], user_id=uid, tenant_id=tid)

    # 3. role scope ----------------------------------------------------------------
    if user.role not in spec.roles:
        _fail(db, code="forbidden", message="Your role cannot use this tool", status=403,
              event_type="tool.execute", tool=spec.name, user_id=uid, tenant_id=tid, reason="role_not_allowed")

    # 4. arguments -----------------------------------------------------------------
    args = _validate(db, spec, raw_args, event_type="tool.execute", user=user)
    normalized = args.model_dump(mode="json")

    # 5. confirmation (write tools only) -------------------------------------------
    pa = _check_confirmation(db, user, spec, normalized, confirmation_id) if spec.write else None
    pa_id = pa.id if pa else None

    # 6. execution + success audit in ONE transaction ------------------------------
    try:
        if pa is not None:
            # atomic single-use claim: only one concurrent caller can flip pending → executed
            res = db.execute(
                update(PendingAction)
                .where(PendingAction.id == pa_id, PendingAction.status == "pending")
                .values(status="executed", resolved_at=_now())
            )
            if res.rowcount != 1:
                _fail(db, code="confirmation_invalid", status=409, reason="confirmation_executed",
                      message="The confirmation is invalid, expired, already used, or does not match this request",
                      event_type="tool.execute", tool=spec.name, user_id=uid, tenant_id=tid,
                      resource=f"action:{pa_id}")
        result = IMPLEMENTATIONS[spec.name](db, user, args)
        details = {"action_id": pa_id} if pa_id else {}
        for key in ("ticket_ref", "previous_status"):
            if key in result:
                details[key] = result[key]
        if "previous_status" in result:
            details["new_status"] = result["status"]
        record_audit(db, event_type="tool.execute", outcome="success", tenant_id=tid, user_id=uid,
                     tool=spec.name, resource=f"action:{pa_id}" if pa_id else None, details=details)
        db.commit()
        return result
    except GatewayError:
        raise
    except ToolNotFound:
        _fail(db, code="not_found", message="Not found", status=404, event_type="tool.execute",
              tool=spec.name, user_id=uid, tenant_id=tid, reason="not_found_or_not_visible")
    except Exception:
        log.exception("tool %s failed", spec.name)
        _fail(db, code="tool_failed", message="The tool failed unexpectedly", status=500,
              event_type="tool.execute", tool=spec.name, user_id=uid, tenant_id=tid, reason="exception")
