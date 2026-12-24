"""update_ticket_status: the write tool that only IT staff and admins may use."""
import csv
import io
import json

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.mcp_gateway import gateway
from app.mcp_gateway.gateway import GatewayError
from app.models import AuditEvent, Ticket
from tests.test_gateway import ARGS, count, create_ticket_as, get_user, last_audit, run


def make_ticket(db, email="emp.eng@acme.com", tenant="acme"):
    return create_ticket_as(db, email, tenant)["ticket_ref"]


def change(db, who, ref, status, **kw):
    u = get_user(db, who, kw.get("tenant", "acme"))
    args = {"ticket_ref": ref, "status": status}
    pa = gateway.propose(db, u, "update_ticket_status", args)
    return run(db, u, "update_ticket_status", args, pa.id)


# ------------------------------------------------------------------ gateway level
@pytest.mark.parametrize("staff", ["it@acme.com", "admin@acme.com"])
def test_staff_can_change_status_after_confirmation(staff):
    with SessionLocal() as db:
        ref = make_ticket(db)
        res = change(db, staff, ref, "in_progress")
        assert res == {"ticket_ref": ref, "previous_status": "open", "status": "in_progress"}
        assert db.get(Ticket, 1).status == "in_progress"
        ev = last_audit(db)
        assert ev.details["previous_status"] == "open" and ev.details["new_status"] == "in_progress"
        assert ev.user_id == get_user(db, staff).id  # who did it


def test_employees_cannot_propose_or_execute_status_changes():
    with SessionLocal() as db:
        ref = make_ticket(db)  # emp.eng owns this ticket — ownership doesn't grant the right to close it
        for email in ["emp.eng@acme.com", "emp.sales@acme.com"]:
            u = get_user(db, email)
            args = {"ticket_ref": ref, "status": "closed"}
            with pytest.raises(GatewayError) as e:
                gateway.propose(db, u, "update_ticket_status", args)
            assert e.value.code == "forbidden" and last_audit(db).details["reason"] == "role_not_allowed"
            # even with a valid confirmation that the *staff* flow created for someone else, or a made-up one
            with pytest.raises(GatewayError) as e:
                run(db, u, "update_ticket_status", args, "00000000-0000-0000-0000-000000000000")
            assert e.value.code == "forbidden"
        assert db.get(Ticket, 1).status == "open"


def test_status_change_needs_confirmation_and_is_bound_to_exact_arguments():
    with SessionLocal() as db:
        ref = make_ticket(db)
        it = get_user(db, "it@acme.com")
        with pytest.raises(GatewayError) as e:
            run(db, it, "update_ticket_status", {"ticket_ref": ref, "status": "closed"})
        assert e.value.code == "confirmation_required"
        pa = gateway.propose(db, it, "update_ticket_status", {"ticket_ref": ref, "status": "resolved"})
        with pytest.raises(GatewayError) as e:  # approved "resolved", attacker swaps in "closed"
            run(db, it, "update_ticket_status", {"ticket_ref": ref, "status": "closed"}, pa.id)
        assert e.value.code == "confirmation_invalid"
        assert db.get(Ticket, 1).status == "open"


def test_cross_tenant_and_missing_tickets_are_not_found_at_proposal_time():
    with SessionLocal() as db:
        ref = make_ticket(db)  # ACME-00001
        g_admin = get_user(db, "admin@globex.com", "globex")
        for bad in [ref, "GLOBEX-00001", "ACME-09999"]:
            with pytest.raises(GatewayError) as e:
                gateway.propose(db, g_admin, "update_ticket_status", {"ticket_ref": bad, "status": "closed"})
            assert e.value.code == "not_found"
        # also at execution time, if someone bypasses the proposal step with a stolen-looking id
        with pytest.raises(GatewayError):
            run(db, g_admin, "update_ticket_status", {"ticket_ref": ref, "status": "closed"}, "nope")
        assert db.get(Ticket, 1).status == "open"


@pytest.mark.parametrize("args", [
    {"ticket_ref": "ACME-00001", "status": "deleted"},
    {"ticket_ref": "ACME-00001"},
    {"status": "closed"},
    {"ticket_ref": "ACME-00001", "status": "closed", "tenant_id": 2},
    {"ticket_ref": "1; DROP TABLE tickets", "status": "closed"},
])
def test_invalid_status_change_arguments(args):
    with SessionLocal() as db:
        make_ticket(db)
        with pytest.raises(GatewayError) as e:
            gateway.propose(db, get_user(db, "it@acme.com"), "update_ticket_status", args)
        assert e.value.code == "invalid_arguments"


# ------------------------------------------------------------------ API + chat level
def propose_api(client, headers, ref, status):
    return client.post("/actions", headers=headers, json={"tool": "update_ticket_status",
                                                          "arguments": {"ticket_ref": ref, "status": status}})


def new_ticket_via_api(client, headers):
    pa = client.post("/actions", headers=headers, json={"tool": "create_ticket", "arguments": ARGS}).json()
    return client.post(f"/actions/{pa['id']}/confirm", headers=headers).json()["result"]["ticket_ref"]


def test_status_flow_through_the_rest_api(client, login):
    emp, it = login("acme", "emp.eng@acme.com"), login("acme", "it@acme.com")
    ref = new_ticket_via_api(client, emp)
    r = propose_api(client, it, ref, "resolved")
    assert r.status_code == 201 and "resolved" in r.json()["summary"]
    assert client.get("/tickets", headers=it).json()[0]["status"] == "open"  # nothing changed yet
    done = client.post(f"/actions/{r.json()['id']}/confirm", headers=it)
    assert done.status_code == 200 and done.json()["result"]["status"] == "resolved"
    assert client.get("/tickets", headers=emp).json()[0]["status"] == "resolved"  # the owner sees the update


def test_employee_is_refused_by_the_rest_api(client, login):
    emp = login("acme", "emp.eng@acme.com")
    ref = new_ticket_via_api(client, emp)
    r = propose_api(client, emp, ref, "closed")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "forbidden"
    assert client.get("/tickets", headers=emp).json()[0]["status"] == "open"


def test_rest_propose_rejects_unknown_read_and_invalid(client, login):
    it = login("acme", "it@acme.com")
    assert client.post("/actions", headers=it, json={"tool": "drop_db", "arguments": {}}).status_code == 404
    assert client.post("/actions", headers=it, json={"tool": "search_assets", "arguments": {}}).status_code == 400
    assert client.post("/actions", headers=it, json={"tool": "create_ticket", "arguments": {"title": "x"}}).status_code == 422
    assert client.post("/actions", json={"tool": "create_ticket", "arguments": ARGS}).status_code == 401


def test_chat_proposes_status_change_for_staff_and_refuses_employees(client, login, fake_llm):
    emp, it = login("acme", "emp.eng@acme.com"), login("acme", "it@acme.com")
    ref = new_ticket_via_api(client, emp)
    fake_llm.router_reply = json.dumps({"intent": "update_ticket_status", "arguments": {"ticket_ref": ref, "status": "closed"}})

    body = client.post("/chat", headers=it, json={"question": f"close ticket {ref}"}).json()
    assert body["type"] == "confirmation_required" and body["pending_action"]["tool"] == "update_ticket_status"
    assert client.get("/tickets", headers=it).json()[0]["status"] == "open"  # chat never executes

    denied = client.post("/chat", headers=emp, json={"question": f"close ticket {ref}"}).json()
    assert denied["type"] == "tool_error" and "permission" in denied["answer"]

    missing = {"intent": "update_ticket_status", "arguments": {"ticket_ref": "ACME-09999", "status": "closed"}}
    fake_llm.router_reply = json.dumps(missing)
    assert client.post("/chat", headers=it, json={"question": "close it"}).json()["type"] == "tool_error"

    fake_llm.router_reply = json.dumps({"intent": "update_ticket_status", "arguments": {"ticket_ref": ref}})
    assert client.post("/chat", headers=it, json={"question": "close it"}).json()["type"] == "clarification"


# ------------------------------------------------------------------ audit CSV export
def test_audit_csv_export_is_scoped_and_formula_safe(client, login):
    a = login("acme", "admin@acme.com")
    login("globex", "admin@globex.com")
    client.post("/auth/login", json={"tenant": "acme", "email": "=cmd|' /C calc'!A0@acme.com", "password": "x"})
    r = client.get("/admin/audit/export", headers=a)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert rows and all(row["id"].isdigit() for row in rows)
    with SessionLocal() as db:
        acme_ids = {str(i) for i in db.scalars(select(AuditEvent.id).where(AuditEvent.tenant_id == 1)).all()}
    assert {row["id"] for row in rows} == acme_ids  # nothing from the other tenant
    assert all(row["user_email"] == "" or row["user_email"][0] not in "=+-@" for row in rows)
    # the hostile email only appears inside the JSON details cell, which starts with "{" — never with "="
    assert all(row["details"][:1] not in "=+-@" for row in rows)
    filtered = client.get("/admin/audit/export", headers=a, params={"outcome": "failure"}).text
    assert len(list(csv.DictReader(io.StringIO(filtered)))) == 1
    assert client.get("/admin/audit/export", headers=login("acme", "it@acme.com")).status_code == 403


def test_csv_safe_helper_neutralises_formulas():
    from app.routers.ops import _csv_safe

    for evil in ["=1+1", "+SUM(A1)", "-2+3", "@cmd", "\tx", "\rx"]:
        assert _csv_safe(evil).startswith("'")
    assert _csv_safe("normal") == "normal" and _csv_safe(None) == ""
