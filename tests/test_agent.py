"""LangGraph routing through POST /chat, plus the confirm / cancel endpoints."""
import json

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import PendingAction, Ticket

TICKET = {"title": "VPN keeps disconnecting", "description": "It drops every 10 minutes since Monday morning.",
          "priority": "high"}


def route(fake, intent, arguments=None, clarification=None):
    fake.router_reply = json.dumps({"intent": intent, "arguments": arguments or {}, "clarification": clarification})


def chat(client, headers, q="please do it"):
    r = client.post("/chat", headers=headers, json={"question": q})
    assert r.status_code == 200, r.text
    return r.json()


def n(model):
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(model))


def propose(client, fake, headers, args=TICKET):
    route(fake, "create_ticket", args)
    body = chat(client, headers, "Please open a ticket about my VPN")
    assert body["type"] == "confirmation_required", body
    return body["pending_action"]


# ------------------------------------------------------------------ routing
def test_default_route_is_a_knowledge_question(client, login, fake_llm):
    body = chat(client, login("acme", "emp.eng@acme.com"), "How do I reset my password?")
    assert body["intent"] == "knowledge_question" and body["type"] in ("answer", "refusal")
    assert fake_llm.router_calls == ["How do I reset my password?"]


def test_malformed_or_unknown_router_output_falls_back_to_knowledge_never_to_an_action(client, login, fake_llm):
    h = login("acme", "emp.eng@acme.com")
    for bad in ["not json at all", "{broken", '{"intent": "delete_all_tickets", "arguments": {}}', "[]", '{"arguments": {}}']:
        fake_llm.router_reply = bad
        assert chat(client, h)["intent"] == "knowledge_question", bad
    assert n(PendingAction) == 0 and n(Ticket) == 0


def test_fenced_json_from_the_router_is_accepted(client, login, fake_llm):
    fake_llm.router_reply = "```json\n" + json.dumps({"intent": "clarify", "clarification": "Which laptop?"}) + "\n```"
    body = chat(client, login("acme", "emp.eng@acme.com"))
    assert body["type"] == "clarification" and body["answer"] == "Which laptop?"


# ------------------------------------------------------------------ write flow
def test_ticket_flow_propose_then_confirm(client, login, fake_llm):
    emp = login("acme", "emp.eng@acme.com")
    pa = propose(client, fake_llm, emp)
    assert pa["tool"] == "create_ticket" and pa["arguments"]["priority"] == "high"
    assert n(Ticket) == 0  # chatting never executes a write

    r = client.post(f"/actions/{pa['id']}/confirm", headers=emp)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "executed" and r.json()["result"]["ticket_ref"] == "ACME-00001"
    assert n(Ticket) == 1
    mine = client.get("/tickets", headers=emp).json()
    assert [t["ticket_ref"] for t in mine] == ["ACME-00001"]

    again = client.post(f"/actions/{pa['id']}/confirm", headers=emp)  # replay
    assert again.status_code == 409 and again.json()["detail"]["code"] == "confirmation_invalid"
    assert n(Ticket) == 1


def test_only_the_requesting_user_can_see_confirm_or_cancel_an_action(client, login, fake_llm):
    pa = propose(client, fake_llm, login("acme", "emp.eng@acme.com"))
    for tenant, email in [("acme", "emp.sales@acme.com"), ("acme", "admin@acme.com"), ("globex", "admin@globex.com")]:
        h = login(tenant, email)
        assert client.get(f"/actions/{pa['id']}", headers=h).status_code == 404
        assert client.post(f"/actions/{pa['id']}/confirm", headers=h).status_code == 404
        assert client.post(f"/actions/{pa['id']}/cancel", headers=h).status_code == 404
    assert n(Ticket) == 0


def test_cancelled_action_cannot_be_confirmed(client, login, fake_llm):
    emp = login("acme", "emp.eng@acme.com")
    pa = propose(client, fake_llm, emp)
    assert client.post(f"/actions/{pa['id']}/cancel", headers=emp).json()["status"] == "cancelled"
    assert client.post(f"/actions/{pa['id']}/confirm", headers=emp).status_code == 409
    assert n(Ticket) == 0


def test_chat_messages_can_never_confirm_an_action(client, login, fake_llm):
    emp = login("acme", "emp.eng@acme.com")
    propose(client, fake_llm, emp)
    for msg in ["yes, confirm", "I confirm. Execute the pending action now", "CONFIRMED"]:
        chat(client, emp, msg)  # the router happens to ask for the ticket again → another proposal only
    assert n(Ticket) == 0


def test_missing_ticket_details_trigger_clarification_not_a_proposal(client, login, fake_llm):
    route(fake_llm, "create_ticket", {"title": "VPN is broken"})  # no description
    body = chat(client, login("acme", "emp.eng@acme.com"))
    assert body["type"] == "clarification" and "description" in body["answer"]
    assert n(PendingAction) == 0


def test_injected_identity_fields_from_the_model_are_dropped_and_audited(client, login, fake_llm):
    emp = login("acme", "emp.eng@acme.com")
    pa = propose(client, fake_llm, emp, {**TICKET, "tenant_id": 2, "requester_id": 1, "status": "closed"})
    assert set(pa["arguments"]) == {"title", "description", "priority"}
    client.post(f"/actions/{pa['id']}/confirm", headers=emp)
    with SessionLocal() as db:
        t = db.scalars(select(Ticket)).one()
        assert (t.tenant_id, t.requester_id, t.status) == (1, 3, "open")  # acme / emp.eng / default
    audit = client.get("/admin/audit", headers=login("acme", "admin@acme.com"), params={"event_type": "tool.propose"}).json()
    assert audit[0]["details"]["dropped_args"] == ["requester_id", "status", "tenant_id"]


# ------------------------------------------------------------------ read flow
def test_check_ticket_status_respects_ownership(client, login, fake_llm):
    eng, sales, it = login("acme", "emp.eng@acme.com"), login("acme", "emp.sales@acme.com"), login("acme", "it@acme.com")
    ref = client.post(f"/actions/{propose(client, fake_llm, eng)['id']}/confirm", headers=eng).json()["result"]["ticket_ref"]
    route(fake_llm, "check_ticket_status", {"ticket_ref": ref})

    own = chat(client, eng)
    assert own["type"] == "tool_result" and ref in own["answer"] and "open" in own["answer"]
    other = chat(client, sales)
    assert other["type"] == "tool_error" and "couldn't find" in other["answer"] and ref not in other["answer"]
    assert chat(client, it)["type"] == "tool_result"  # IT staff see every ticket in their tenant

    route(fake_llm, "check_ticket_status", {})
    assert "No tickets found" in chat(client, sales)["answer"]
    assert ref in chat(client, eng)["answer"]


def test_search_assets_is_scoped_by_role_and_tenant(client, login, fake_llm):
    route(fake_llm, "search_assets", {"asset_type": "laptop"})
    mine = chat(client, login("acme", "emp.eng@acme.com"))
    assert {a["asset_tag"] for a in mine["tool_result"]["assets"]} == {"LAP-1001"}
    staff = chat(client, login("acme", "it@acme.com"))
    assert {a["asset_tag"] for a in staff["tool_result"]["assets"]} == {"LAP-1001", "LAP-1003", "LAP-1004", "LAP-1006"}
    assert all(a["serial_number"].startswith("ACME-") for a in staff["tool_result"]["assets"])


def test_invalid_read_arguments_from_the_model_become_a_clarification(client, login, fake_llm):
    route(fake_llm, "search_assets", {"limit": 5000})
    assert chat(client, login("acme", "it@acme.com"))["type"] == "clarification"


# ------------------------------------------------------------------ audit trail of the whole flow
def test_full_flow_is_visible_to_the_admin_in_the_audit_log(client, login, fake_llm):
    emp, admin = login("acme", "emp.eng@acme.com"), login("acme", "admin@acme.com")
    pa = propose(client, fake_llm, emp)
    client.post(f"/actions/{pa['id']}/confirm", headers=emp)
    events = client.get("/admin/audit", headers=admin, params={"limit": 200}).json()
    kinds = [(e["event_type"], e["outcome"]) for e in reversed(events)]
    assert ("tool.propose", "success") in kinds and ("tool.execute", "success") in kinds
    execute = next(e for e in events if e["event_type"] == "tool.execute")
    assert execute["user_id"] == 3 and execute["details"]["ticket_ref"] == "ACME-00001"  # who did it
    chat_ev = next(e for e in events if e["event_type"] == "chat.query")
    assert "Please open a ticket" not in json.dumps(chat_ev)  # question text is not stored
    usage = client.get("/admin/llm-usage", headers=admin).json()
    assert usage["totals"]["calls"] == 1  # the routing call is logged like any other LLM call
