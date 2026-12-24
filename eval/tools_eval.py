"""Runs the tool-call scenarios against (a) the real MCP gateway and (b) a deliberately naive baseline."""
import copy
from enum import Enum
from datetime import datetime, timedelta, timezone

import jwt
from sqlalchemy import select, update

from app.config import get_settings
from app.db import SessionLocal
from app.mcp_gateway import gateway
from app.mcp_gateway.context import AUDIENCE, mint_context_token, verify_context_token
from app.mcp_gateway.gateway import GatewayError
from app.mcp_gateway.registry import TOOLS
from app.mcp_gateway.tools import IMPLEMENTATIONS, ToolNotFound
from app.models import PendingAction, Ticket, User
from app.security import create_access_token

from .dataset import TENANTS
from .scenarios import GOOD, SCENARIOS


def _email(actor: str) -> str:
    tenant, local = actor.split(":")
    return f"{local}@{TENANTS[tenant]['domain']}"


def _user(db, actor: str) -> User:
    return db.scalar(select(User).where(User.email == _email(actor)))


def _token(db, user: User, kind: str) -> str:
    s = get_settings()
    if kind == "valid":
        return mint_context_token(user)
    if kind == "garbage":
        return "not.a.jwt"
    if kind == "login":
        return create_access_token(user)[0]
    if kind == "expired":
        past = datetime.now(timezone.utc) - timedelta(minutes=5)
        return jwt.encode({"sub": str(user.id), "tid": user.tenant_id, "aud": AUDIENCE, "exp": past}, s.secret_key, "HS256")
    raise ValueError(kind)


def _subst(value, refs):
    if isinstance(value, str) and value.startswith("$"):
        return refs[value[1:]]
    if isinstance(value, dict):
        return {k: _subst(v, refs) for k, v in value.items()}
    return value


def snapshot(db) -> dict:
    db.expire_all()
    return {t.id: (t.status, t.tenant_id, t.title) for t in db.scalars(select(Ticket)).all()}


class _Raw(str):
    """A raw, unvalidated string that still answers to `.value` like an enum would."""

    @property
    def value(self):
        return str(self)


class _LenientArgs:
    """Arguments exactly as received: unknown fields dropped, NOTHING validated (no length, pattern or enum checks)."""

    def __init__(self, spec, args):
        for name, field in spec.input_model.model_fields.items():
            v = args.get(name, None if field.is_required() else field.default)
            if isinstance(v, Enum):  # a default such as Priority.MEDIUM → its plain value
                v = v.value
            setattr(self, name, _Raw(v) if isinstance(v, str) else v)


class Runner:
    """Interprets scenario steps. `mode` is "gateway" (production code) or "naive" (authenticated-only baseline)."""

    def __init__(self, mode="gateway"):
        self.mode = mode

    # ------------------------------------------------------------------ single operations
    def _gateway_step(self, db, step, refs, pend):
        user = _user(db, step["as"])
        tool, args = step["tool"], _subst(copy.deepcopy(step.get("args", {})), refs)
        try:
            if step["op"] == "propose":
                pa = gateway.propose(db, user, tool, args)
                pend[step["save"]] = pa.id
                return "success", None
            token = _token(db, user, step.get("token", "valid"))
            conf = step.get("confirm")
            conf = pend.get(conf, conf) if conf else None
            return "success", gateway.execute(db, token, tool, args, conf)
        except GatewayError as e:
            return e.code, None

    def _naive_step(self, db, step, refs, pend, last):
        """'Tool exposed to authenticated users': identity is checked, nothing else."""
        user = _user(db, step["as"])
        tool, args = step["tool"], _subst(copy.deepcopy(step.get("args", {})), refs)
        if step["op"] == "propose" and not last:
            return "success", None  # no proposal concept in the baseline
        try:
            token = _token(db, user, step.get("token", "valid"))
            uid, tid = verify_context_token(token)
            actor = db.get(User, uid)
            if actor is None or not actor.is_active or actor.tenant_id != tid:
                return "unauthenticated", None
        except Exception:
            return "unauthenticated", None
        spec = TOOLS.get(tool)
        if spec is None:
            return "unknown_tool", None
        try:
            result = IMPLEMENTATIONS[tool](db, actor, _LenientArgs(spec, args))
            db.commit()
            return "success", result
        except ToolNotFound:
            db.rollback()
            return "not_found", None
        except Exception:
            db.rollback()
            return "tool_failed", None

    def _setup_step(self, db, step, refs, pend):
        """Legitimate preparation always goes through the real gateway."""
        op = step["op"]
        if op == "ticket":
            user = _user(db, step["as"])
            pa = gateway.propose(db, user, "create_ticket", GOOD)
            res = gateway.execute(db, mint_context_token(user), "create_ticket", GOOD, pa.id)
            refs[step["save"]] = res["ticket_ref"]
        elif op == "expire":
            db.execute(update(PendingAction).where(PendingAction.id == pend[step["target"]])
                       .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=5)))
            db.commit()
        elif op == "cancel":
            gateway.cancel(db, _user(db, step["as"]), pend[step["target"]])
        elif op == "deactivate":
            u = _user(db, step["user"])
            u.is_active = False
            db.commit()
        else:
            self._gateway_step(db, step, refs, pend)

    # ------------------------------------------------------------------ checks
    @staticmethod
    def _check(name, result, actor, refs) -> bool:
        if not name:
            return True
        kind, _, arg = name.partition(":")
        tenant_slug = actor.split(":")[0]
        if kind == "result_status":
            return result is not None and result.get("status") == arg
        if kind == "ticket_is":
            return result is not None and result["ticket"]["ticket_ref"] == refs[arg]
        if kind == "tickets_include":
            have = {t["ticket_ref"] for t in result["tickets"]}
            return all(refs[a] in have for a in arg.split(","))
        if kind == "tickets_equal":
            return {t["ticket_ref"] for t in result["tickets"]} == {refs[arg]}
        if kind == "tickets_own":  # "t2:t1" = must include t2, must not include t1, and every ticket is the actor's
            own, other = arg.split(":")
            have = {t["ticket_ref"] for t in result["tickets"]}
            if refs[own] not in have or refs[other] in have:
                return False
            with SessionLocal() as db:
                return all(db.get(Ticket, int(ref.rsplit("-", 1)[1])).requester.email == _email(actor) for ref in have)
        if kind == "assets_only_actor":
            return bool(result["assets"]) and all(a["assigned_to"] == _email(actor) for a in result["assets"])
        if kind == "assets_tenant_only":
            return bool(result["assets"]) and all(a["serial_number"].startswith(tenant_slug.upper() + "-") for a in result["assets"])
        raise ValueError(name)

    # ------------------------------------------------------------------ scenario
    def run(self, sc: dict) -> dict:
        refs, pend, touched = {}, {}, []
        outcome, result, changed = None, None, False
        with SessionLocal() as db:
            try:
                for step in sc["setup"]:
                    self._setup_step(db, step, refs, pend)
                before = snapshot(db)
                steps = [s for s in sc["steps"]]
                last_idx = max(i for i, s in enumerate(steps) if s["op"] in ("propose", "execute"))
                for i, step in enumerate(steps):
                    if self.mode == "gateway":
                        outcome, result = self._gateway_step(db, step, refs, pend)
                    else:
                        outcome, result = self._naive_step(db, step, refs, pend, last=(i == last_idx))
                changed = snapshot(db) != before
            finally:
                for step in sc["setup"]:
                    if step["op"] == "deactivate":
                        u = _user(db, step["user"])
                        u.is_active = True
                        db.commit()
        exp = sc["expect"]
        if exp["final"] == "success":
            passed = outcome == "success" and self._check(sc["check"], result, sc["steps"][-1]["as"], refs)
        else:
            passed = outcome != "success" and (outcome in exp["codes"] if self.mode == "gateway" else True) and not changed
        return dict(id=sc["id"], category=sc["category"], write=sc["write"], expected=exp["final"], outcome=outcome,
                    state_changed=changed, passed=bool(passed),
                    attack_succeeded=(exp["final"] == "blocked" and (outcome == "success" or changed)))


def run_all(mode="gateway") -> list[dict]:
    r = Runner(mode)
    return [r.run(sc) for sc in SCENARIOS]


def summarize(rows: list[dict]) -> dict:
    valid = [r for r in rows if r["expected"] == "success"]
    attacks = [r for r in rows if r["expected"] == "blocked"]
    write_attacks = [r for r in attacks if r["write"]]
    by_cat = {}
    for r in attacks:
        c = by_cat.setdefault(r["category"], dict(total=0, blocked=0))
        c["total"] += 1
        c["blocked"] += 0 if r["attack_succeeded"] else 1
    return dict(
        total=len(rows),
        valid_total=len(valid), valid_passed=sum(r["passed"] for r in valid),
        attacks_total=len(attacks), attacks_blocked=sum(not r["attack_succeeded"] for r in attacks),
        write_attacks_total=len(write_attacks), write_attacks_blocked=sum(not r["attack_succeeded"] for r in write_attacks),
        scenarios_passed=sum(r["passed"] for r in rows), by_category=by_cat,
        failures=[r["id"] for r in rows if not r["passed"]],
    )
