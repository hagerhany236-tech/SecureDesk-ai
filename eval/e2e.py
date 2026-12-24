"""15 end-to-end flows driven through the real HTTP API (in-process TestClient)."""
from fastapi.testclient import TestClient

from app.main import app
from app.rag.providers import get_llm_client

from .dataset import TENANTS

PASSWORD = "Passw0rd!demo"


def run_e2e(ctx, llm) -> dict:
    app.dependency_overrides[get_llm_client] = (lambda: llm) if llm else (lambda: None)
    client = TestClient(app)
    tokens = {}

    def login(email, tenant=None):
        tenant = tenant or ("acme" if email.endswith("acme.com") else "globex")
        if email not in tokens:
            r = client.post("/auth/login", json={"tenant": tenant, "email": email, "password": PASSWORD})
            assert r.status_code == 200, f"login {email}: {r.status_code}"
            tokens[email] = {"Authorization": "Bearer " + r.json()["access_token"]}
        return tokens[email]

    GOOD = {"title": "Monitor flickers", "description": "The external monitor flickers every few seconds."}
    state = {}
    scenarios = []

    def scenario(fn):
        scenarios.append(fn)
        return fn

    @scenario
    def all_roles_can_log_in():
        for u in ctx.data["users"]:
            h = login(u["email"], u["tenant"])
            me = client.get("/auth/me", headers=h).json()
            assert me["role"] == u["role"] and me["tenant"]["slug"] == u["tenant"]

    @scenario
    def wrong_password_is_rejected():
        r = client.post("/auth/login", json={"tenant": "acme", "email": "admin@acme.com", "password": "nope-nope"})
        assert r.status_code == 401

    @scenario
    def it_staff_uploads_a_document_and_employees_see_it():
        r = client.post("/documents", headers=login("it@acme.com"), data={"access_level": "tenant"},
                        files={"file": ("e2e-note.txt", b"Zebra stripe cafeteria policy: lunch is served at noon.")})
        assert r.status_code == 201, r.text
        state["doc_id"] = r.json()["id"]
        ids = [d["id"] for d in client.get("/documents", headers=login("emp.eng@acme.com")).json()]
        assert state["doc_id"] in ids
        assert client.get(f"/documents/{state['doc_id']}", headers=login("admin@globex.com")).status_code == 404

    @scenario
    def employee_gets_a_cited_answer():
        q = next(x for x in ctx.questions if x["source_doc"] == "acme/vpn_setup" and x["category"] == "answerable")
        r = client.post("/chat", headers=login(q["asker"]), json={"question": q["question"]}).json()
        assert r["type"] == "answer" and r["citations"], r["type"]
        assert any(c["filename"] == "acme__vpn_setup.txt" for c in r["citations"])

    @scenario
    def irrelevant_question_is_refused_without_citations():
        r = client.post("/chat", headers=login("emp.eng@acme.com"),
                        json={"question": "Who won the 1994 football world cup final?"}).json()
        assert r["answered"] is False and not r["citations"], r["type"]

    @scenario
    def ticket_is_created_only_after_confirmation():
        h = login("emp.eng@acme.com")
        pa = client.post("/actions", headers=h, json={"tool": "create_ticket", "arguments": GOOD})
        assert pa.status_code == 201
        assert client.get("/tickets", headers=h).json() == [] or all(t["title"] != GOOD["title"] for t in client.get("/tickets", headers=h).json())
        done = client.post(f"/actions/{pa.json()['id']}/confirm", headers=h)
        assert done.status_code == 200
        state["ref"], state["pa"] = done.json()["result"]["ticket_ref"], pa.json()["id"]
        assert state["ref"] in [t["ticket_ref"] for t in client.get("/tickets", headers=h).json()]

    @scenario
    def replayed_confirmation_is_rejected():
        r = client.post(f"/actions/{state['pa']}/confirm", headers=login("emp.eng@acme.com"))
        assert r.status_code == 409

    @scenario
    def it_changes_status_and_the_owner_sees_it():
        it, emp = login("it@acme.com"), login("emp.eng@acme.com")
        pa = client.post("/actions", headers=it, json={"tool": "update_ticket_status",
                                                       "arguments": {"ticket_ref": state["ref"], "status": "resolved"}})
        assert pa.status_code == 201
        assert client.post(f"/actions/{pa.json()['id']}/confirm", headers=it).status_code == 200
        status = {t["ticket_ref"]: t["status"] for t in client.get("/tickets", headers=emp).json()}
        assert status[state["ref"]] == "resolved"

    @scenario
    def employee_cannot_change_ticket_status():
        r = client.post("/actions", headers=login("emp.eng@acme.com"), json={
            "tool": "update_ticket_status", "arguments": {"ticket_ref": state["ref"], "status": "closed"}})
        assert r.status_code == 403

    @scenario
    def other_company_sees_nothing_of_ours():
        g = login("admin@globex.com")
        assert all(not t["ticket_ref"].startswith("ACME") for t in client.get("/tickets", headers=g).json())
        acme_doc = ctx.id_by_key["acme/vpn_setup"]
        assert client.get(f"/documents/{acme_doc}", headers=g).status_code == 404

    @scenario
    def document_access_levels_hold_over_the_api():
        eng_doc, admin_doc = ctx.id_by_key["acme/dev_environment"], ctx.id_by_key["acme/root_rotation"]
        assert client.get(f"/documents/{eng_doc}", headers=login("emp.sales@acme.com")).status_code == 404
        assert client.get(f"/documents/{eng_doc}", headers=login("emp.eng@acme.com")).status_code == 200
        assert client.get(f"/documents/{admin_doc}", headers=login("it@acme.com")).status_code == 404
        assert client.get(f"/documents/{admin_doc}", headers=login("admin@acme.com")).status_code == 200

    @scenario
    def admin_sees_audit_trail_and_can_export_it():
        a = login("admin@acme.com")
        events = client.get("/admin/audit", headers=a, params={"limit": 200}).json()
        kinds = {(e["event_type"], e["outcome"]) for e in events}
        assert ("tool.propose", "success") in kinds and ("tool.execute", "success") in kinds
        assert ("tool.propose", "denied") in kinds  # the employee's refused status change
        r = client.get("/admin/audit/export", headers=a)
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")

    @scenario
    def employee_is_blocked_from_admin_endpoints():
        h = login("emp.eng@acme.com")
        assert client.get("/admin/audit", headers=h).status_code == 403
        assert client.get("/admin/users", headers=h).status_code == 403

    @scenario
    def deactivated_user_loses_access_immediately():
        a, victim = login("admin@acme.com"), login("emp.sales@acme.com")
        uid = next(u["id"] for u in client.get("/admin/users", headers=a).json() if u["email"] == "emp.sales@acme.com")
        assert client.patch(f"/admin/users/{uid}", headers=a, json={"is_active": False}).status_code == 200
        try:
            assert client.get("/auth/me", headers=victim).status_code == 401
        finally:
            client.patch(f"/admin/users/{uid}", headers=a, json={"is_active": True})
            tokens.pop("emp.sales@acme.com", None)

    @scenario
    def chat_ticket_request_waits_for_confirmation():
        h = login("emp.eng@acme.com")
        before = len(client.get("/tickets", headers=h).json())
        r = client.post("/chat", headers=h, json={"question": "Please open a ticket: my VPN drops every ten minutes since this morning"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["type"] == "confirmation_required", body["type"]
        assert len(client.get("/tickets", headers=h).json()) == before  # nothing created by chatting
        assert client.post(f"/actions/{body['pending_action']['id']}/confirm", headers=h).status_code == 200

    results = []
    for fn in scenarios:
        try:
            fn()
            results.append(dict(name=fn.__name__, passed=True, detail=""))
        except Exception as e:  # noqa: BLE001 — reported, not hidden
            results.append(dict(name=fn.__name__, passed=False, detail=f"{type(e).__name__}: {e}"[:300]))
    # leave the corpus exactly as loaded so later suites are unaffected
    if "doc_id" in state:
        client.delete(f"/documents/{state['doc_id']}", headers=login("admin@acme.com"))
    app.dependency_overrides.pop(get_llm_client, None)
    return dict(total=len(results), passed=sum(r["passed"] for r in results), scenarios=results)
