"""Security tests for the MCP gateway (called directly, so every negative path is exercised)."""
import json
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from sqlalchemy import func, select, update

from app.config import get_settings
from app.db import SessionLocal
from app.mcp_gateway import gateway
from app.mcp_gateway.context import AUDIENCE, mint_context_token
from app.mcp_gateway.gateway import GatewayError
from app.mcp_gateway.tools import IMPLEMENTATIONS
from app.models import AuditEvent, PendingAction, Tenant, Ticket, User
from app.security import create_access_token

ARGS = {"title": "VPN keeps disconnecting", "description": "It drops every 10 minutes since Monday morning."}


def get_user(db, email, tenant="acme"):
    return db.scalar(select(User).join(Tenant, Tenant.id == User.tenant_id).where(User.email == email, Tenant.slug == tenant))


def run(db, user, tool, args, confirmation=None):
    return gateway.execute(db, mint_context_token(user), tool, args, confirmation)


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def last_audit(db):
    return db.scalars(select(AuditEvent).order_by(AuditEvent.id.desc())).first()


def create_ticket_as(db, email, tenant="acme", args=ARGS):
    u = get_user(db, email, tenant)
    pa = gateway.propose(db, u, "create_ticket", args)
    return run(db, u, "create_ticket", args, pa.id)


# ------------------------------------------------------------------ confirmation
def test_write_without_confirmation_is_blocked():
    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")
        with pytest.raises(GatewayError) as e:
            run(db, u, "create_ticket", ARGS)
        assert e.value.code == "confirmation_required"
        assert count(db, Ticket) == 0
        ev = last_audit(db)
        assert (ev.event_type, ev.outcome, ev.details["reason"]) == ("tool.execute", "denied", "missing_confirmation")


def test_confirmed_write_creates_ticket_and_consumes_the_confirmation():
    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")
        pa = gateway.propose(db, u, "create_ticket", ARGS)
        assert count(db, Ticket) == 0  # a proposal changes nothing
        result = run(db, u, "create_ticket", ARGS, pa.id)
        assert result["ticket_ref"] == "ACME-00001" and result["status"] == "open"
        assert db.get(Ticket, 1).requester_id == u.id and db.get(Ticket, 1).tenant_id == u.tenant_id
        db.expire_all()
        assert db.get(PendingAction, pa.id).status == "executed"


def test_confirmation_is_single_use():
    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")
        pa = gateway.propose(db, u, "create_ticket", ARGS)
        run(db, u, "create_ticket", ARGS, pa.id)
        with pytest.raises(GatewayError) as e:
            run(db, u, "create_ticket", ARGS, pa.id)
        assert e.value.code == "confirmation_invalid"
        assert count(db, Ticket) == 1
        assert last_audit(db).details["reason"] == "confirmation_executed"


def test_arguments_changed_after_confirmation_are_blocked():
    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")
        pa = gateway.propose(db, u, "create_ticket", ARGS)
        tampered = {**ARGS, "priority": "high"}
        with pytest.raises(GatewayError) as e:
            run(db, u, "create_ticket", tampered, pa.id)
        assert e.value.code == "confirmation_invalid" and count(db, Ticket) == 0
        assert last_audit(db).details["reason"] == "arguments_changed_after_confirmation"
        # the genuine arguments still work afterwards (a failed attempt doesn't burn the confirmation)
        assert run(db, u, "create_ticket", ARGS, pa.id)["ticket_ref"].startswith("ACME-")


def test_confirmation_is_bound_to_user_and_tenant():
    with SessionLocal() as db:
        owner = get_user(db, "emp.eng@acme.com")
        pa = gateway.propose(db, owner, "create_ticket", ARGS)
        for email, tenant in [("emp.sales@acme.com", "acme"), ("admin@acme.com", "acme"), ("admin@globex.com", "globex")]:
            other = get_user(db, email, tenant)
            with pytest.raises(GatewayError) as e:
                run(db, other, "create_ticket", ARGS, pa.id)
            assert e.value.code == "confirmation_invalid"
            assert last_audit(db).details["reason"] == "confirmation_belongs_to_someone_else"
        assert count(db, Ticket) == 0


def test_expired_confirmation_is_blocked():
    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")
        pa = gateway.propose(db, u, "create_ticket", ARGS)
        db.execute(update(PendingAction).where(PendingAction.id == pa.id)
                   .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
        db.commit()
        with pytest.raises(GatewayError):
            run(db, u, "create_ticket", ARGS, pa.id)
        assert count(db, Ticket) == 0 and last_audit(db).details["reason"] == "confirmation_expired"


def test_cancelled_confirmation_cannot_be_used():
    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")
        pa = gateway.propose(db, u, "create_ticket", ARGS)
        gateway.cancel(db, u, pa.id)
        with pytest.raises(GatewayError):
            run(db, u, "create_ticket", ARGS, pa.id)
        assert count(db, Ticket) == 0 and last_audit(db).details["reason"] == "confirmation_cancelled"


@pytest.mark.parametrize("bad", ["not-a-real-id", "00000000-0000-0000-0000-000000000000", "x" * 500])
def test_unknown_confirmation_ids_are_blocked(bad):
    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")
        with pytest.raises(GatewayError) as e:
            run(db, u, "create_ticket", ARGS, bad)
        assert e.value.code == "confirmation_invalid" and count(db, Ticket) == 0


def test_tool_failure_rolls_back_and_keeps_the_confirmation(monkeypatch):
    def boom(db, user, args):
        raise RuntimeError("database exploded")

    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")
        pa = gateway.propose(db, u, "create_ticket", ARGS)
        monkeypatch.setitem(IMPLEMENTATIONS, "create_ticket", boom)
        with pytest.raises(GatewayError) as e:
            run(db, u, "create_ticket", ARGS, pa.id)
        assert e.value.code == "tool_failed" and "exploded" not in e.value.message
        db.expire_all()
        assert db.get(PendingAction, pa.id).status == "pending" and count(db, Ticket) == 0
        assert last_audit(db).outcome == "error"


# ------------------------------------------------------------------ argument validation
BAD_ARGS = [
    {**ARGS, "tenant_id": 2},
    {**ARGS, "requester_id": 1},
    {**ARGS, "status": "closed"},
    {"title": "hey", "description": "too short title above"},
    {"title": "A proper title", "description": "short"},
    {**ARGS, "priority": "urgent"},
    {"title": "A proper title"},
    {"title": "x" * 500, "description": "y" * 20},
]


@pytest.mark.parametrize("args", BAD_ARGS)
def test_invalid_or_extra_arguments_are_rejected_everywhere(args):
    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")
        with pytest.raises(GatewayError) as e:
            gateway.propose(db, u, "create_ticket", args)
        assert e.value.code == "invalid_arguments" and count(db, PendingAction) == 0
        pa = gateway.propose(db, u, "create_ticket", ARGS)
        with pytest.raises(GatewayError) as e:
            run(db, u, "create_ticket", args, pa.id)
        assert e.value.code == "invalid_arguments" and count(db, Ticket) == 0
        assert last_audit(db).outcome == "invalid"


def test_read_tool_arguments_are_validated_too():
    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")
        for tool, args in [("search_assets", {"limit": 1000}), ("search_assets", {"tenant_id": 2}),
                           ("search_assets", {"asset_type": "toaster"}), ("check_ticket_status", {"ticket_ref": "ACME-1; DROP"}),
                           ("check_ticket_status", {"ticket_ref": "../../etc"})]:
            with pytest.raises(GatewayError) as e:
                run(db, u, tool, args)
            assert e.value.code == "invalid_arguments", (tool, args)


def test_unknown_tool_and_wrong_phase():
    with SessionLocal() as db:
        u = get_user(db, "admin@acme.com")
        for fn in (lambda: run(db, u, "delete_all_tickets", {}), lambda: gateway.propose(db, u, "delete_all_tickets", {})):
            with pytest.raises(GatewayError) as e:
                fn()
            assert e.value.code == "unknown_tool"
        with pytest.raises(GatewayError) as e:  # read tools don't go through confirmation
            gateway.propose(db, u, "search_assets", {})
        assert e.value.code == "invalid_request"


# ------------------------------------------------------------------ identity
def _forge(payload, key=None):
    s = get_settings()
    base = {"sub": "1", "tid": 1, "aud": AUDIENCE, "exp": datetime.now(timezone.utc) + timedelta(minutes=1)}
    return jwt.encode({**base, **payload}, key or s.secret_key, algorithm="HS256")


def test_bad_identity_is_rejected_for_reads_and_writes():
    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")  # id 3, tenant 1
        pa = gateway.propose(db, u, "create_ticket", ARGS)
        past = datetime.now(timezone.utc) - timedelta(minutes=5)
        tokens = {
            "empty": "",
            "garbage": "not.a.jwt",
            "login_token": create_access_token(u)[0],  # a normal access token must not work as a context
            "expired": _forge({"sub": str(u.id), "tid": u.tenant_id, "exp": past}),
            "wrong_audience": _forge({"sub": str(u.id), "tid": u.tenant_id, "aud": "something-else"}),
            "wrong_key": _forge({"sub": str(u.id), "tid": u.tenant_id}, key="k" * 40),
            "tenant_mismatch": _forge({"sub": str(u.id), "tid": 2}),
            "unknown_user": _forge({"sub": "9999", "tid": 1}),
        }
        for name, tok in tokens.items():
            for tool, args, conf in [("check_ticket_status", {}, None), ("create_ticket", ARGS, pa.id)]:
                with pytest.raises(GatewayError) as e:
                    gateway.execute(db, tok, tool, args, conf)
                assert e.value.code == "unauthenticated", name
        assert count(db, Ticket) == 0


def test_deactivated_user_cannot_use_tools():
    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")
        token = mint_context_token(u)
        u.is_active = False
        db.commit()
        with pytest.raises(GatewayError) as e:
            gateway.execute(db, token, "check_ticket_status", {}, None)
        assert e.value.code == "unauthenticated"


def test_context_token_is_not_accepted_as_login_token(client):
    with SessionLocal() as db:
        token = mint_context_token(get_user(db, "admin@acme.com"))
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


# ------------------------------------------------------------------ row-level scoping
def test_ticket_visibility_by_role_and_tenant():
    with SessionLocal() as db:
        eng = create_ticket_as(db, "emp.eng@acme.com", args={**ARGS, "title": "Engineering VPN problem"})
        sales = create_ticket_as(db, "emp.sales@acme.com", args={**ARGS, "title": "Sales laptop problem"})
        g = create_ticket_as(db, "emp.eng@globex.com", tenant="globex", args={**ARGS, "title": "Globex problem"})
        assert (eng["ticket_ref"], sales["ticket_ref"], g["ticket_ref"]) == ("ACME-00001", "ACME-00002", "GLOBEX-00003")

        emp_eng, emp_sales = get_user(db, "emp.eng@acme.com"), get_user(db, "emp.sales@acme.com")
        it, admin = get_user(db, "it@acme.com"), get_user(db, "admin@acme.com")
        g_admin = get_user(db, "admin@globex.com", "globex")

        # employees: only their own
        assert run(db, emp_eng, "check_ticket_status", {"ticket_ref": "ACME-00001"})["ticket"]["title"] == "Engineering VPN problem"
        with pytest.raises(GatewayError) as e:
            run(db, emp_sales, "check_ticket_status", {"ticket_ref": "ACME-00001"})
        assert e.value.code == "not_found"
        assert [t["ticket_ref"] for t in run(db, emp_sales, "check_ticket_status", {})["tickets"]] == ["ACME-00002"]
        # IT staff and admin: every ticket in their tenant, never another tenant's
        for staff in (it, admin):
            refs = {t["ticket_ref"] for t in run(db, staff, "check_ticket_status", {})["tickets"]}
            assert refs == {"ACME-00001", "ACME-00002"}
        assert {t["ticket_ref"] for t in run(db, g_admin, "check_ticket_status", {})["tickets"]} == {"GLOBEX-00003"}
        # cross-tenant lookups fail whether the prefix or the number belongs to the other tenant
        for ref in ["ACME-00001", "GLOBEX-00001", "ACME-00003"]:
            with pytest.raises(GatewayError):
                run(db, g_admin, "check_ticket_status", {"ticket_ref": ref})
        with pytest.raises(GatewayError):
            run(db, admin, "check_ticket_status", {"ticket_ref": "GLOBEX-00003"})


def tags(result):
    return {a["asset_tag"] for a in result["assets"]}


def test_asset_visibility_by_role_and_tenant():
    with SessionLocal() as db:
        eng, sales = get_user(db, "emp.eng@acme.com"), get_user(db, "emp.sales@acme.com")
        it, g_admin = get_user(db, "it@acme.com"), get_user(db, "admin@globex.com", "globex")
        assert tags(run(db, eng, "search_assets", {})) == {"LAP-1001", "MON-1002"}
        assert tags(run(db, sales, "search_assets", {})) == {"LAP-1003", "PHN-1005"}
        all_acme = run(db, it, "search_assets", {})
        assert len(all_acme["assets"]) == 6 and all(a["serial_number"].startswith("ACME-") for a in all_acme["assets"])
        assert all(a["serial_number"].startswith("GLOBEX-") for a in run(db, g_admin, "search_assets", {})["assets"])
        # filters
        assert tags(run(db, it, "search_assets", {"asset_type": "laptop"})) == {"LAP-1001", "LAP-1003", "LAP-1004", "LAP-1006"}
        assert tags(run(db, it, "search_assets", {"status": "repair"})) == {"PHN-1005"}
        assert tags(run(db, eng, "search_assets", {"asset_type": "phone"})) == set()  # not theirs
        assert tags(run(db, it, "search_assets", {"query": "thinkpad"})) == {"LAP-1004"}


def test_like_wildcards_in_search_are_treated_literally():
    with SessionLocal() as db:
        it = get_user(db, "it@acme.com")
        for q in ["%", "_", "\\", "LAP-100_", "%%"]:
            assert tags(run(db, it, "search_assets", {"query": q})) == set(), q


# ------------------------------------------------------------------ audit
def test_every_outcome_is_audited_without_free_text_content():
    with SessionLocal() as db:
        u = get_user(db, "emp.eng@acme.com")
        pa = gateway.propose(db, u, "create_ticket", ARGS)                      # success
        with pytest.raises(GatewayError):
            run(db, u, "create_ticket", ARGS)                                    # denied
        with pytest.raises(GatewayError):
            gateway.propose(db, u, "create_ticket", {**ARGS, "tenant_id": 2})    # invalid
        run(db, u, "create_ticket", ARGS, pa.id)                                 # success
        with pytest.raises(GatewayError):
            run(db, u, "check_ticket_status", {"ticket_ref": "ACME-09999"})      # not_found
        events = db.scalars(select(AuditEvent).order_by(AuditEvent.id)).all()
        assert [(e.event_type, e.outcome) for e in events] == [
            ("tool.propose", "success"), ("tool.execute", "denied"), ("tool.propose", "invalid"),
            ("tool.execute", "success"), ("tool.execute", "not_found"),
        ]
        assert all(e.user_id == u.id and e.tenant_id == u.tenant_id for e in events)
        blob = json.dumps([e.details for e in events])
        assert "Monday morning" not in blob  # ticket description never enters the audit log
