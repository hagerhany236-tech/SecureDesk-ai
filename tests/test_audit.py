import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db import SessionLocal
from app.models import AuditEvent


def test_audit_log_is_append_only_at_the_database_level(client, login):
    client.post("/auth/login", json={"tenant": "acme", "email": "admin@acme.com", "password": "Passw0rd!demo"})
    with SessionLocal() as db:
        assert db.query(AuditEvent).count() >= 1
        for stmt in ["UPDATE audit_events SET outcome = 'tampered'", "DELETE FROM audit_events"]:
            with pytest.raises(DBAPIError) as e:
                db.execute(text(stmt))
            assert "append-only" in str(e.value)
            db.rollback()
        assert db.query(AuditEvent).filter(AuditEvent.outcome == "tampered").count() == 0


def test_login_success_and_failure_are_logged(client, login):
    client.post("/auth/login", json={"tenant": "acme", "email": "emp.eng@acme.com", "password": "wrong-password"})
    client.post("/auth/login", json={"tenant": "nope", "email": "x@y.com", "password": "whatever1"})
    admin = login("acme", "admin@acme.com")
    rows = client.get("/admin/audit", headers=admin, params={"event_type": "auth.login"}).json()
    outcomes = sorted((r["outcome"], r["details"].get("email")) for r in rows)
    assert ("failure", "emp.eng@acme.com") in outcomes and any(o == "success" for o, _ in outcomes)
    assert all("wrong-password" not in str(r) for r in rows)  # passwords are never logged
    # the unknown-tenant failure belongs to no tenant, so no tenant admin can see it
    assert all(r["details"].get("email") != "x@y.com" for r in rows)


def test_audit_endpoint_is_admin_only_and_tenant_scoped(client, login):
    a, g = login("acme", "admin@acme.com"), login("globex", "admin@globex.com")
    assert client.get("/admin/audit", headers=login("acme", "emp.eng@acme.com")).status_code == 403
    assert client.get("/admin/audit", headers=login("acme", "it@acme.com")).status_code == 403
    ids_a = {r["id"] for r in client.get("/admin/audit", headers=a).json()}
    ids_g = {r["id"] for r in client.get("/admin/audit", headers=g).json()}
    assert ids_a and ids_g and not (ids_a & ids_g)
    assert all(r["tenant_id"] == 1 for r in client.get("/admin/audit", headers=a).json())


def test_audit_filters_and_pagination(client, login):
    admin = login("acme", "admin@acme.com")
    for _ in range(4):
        login("acme", "emp.eng@acme.com")
    page1 = client.get("/admin/audit", headers=admin, params={"limit": 2}).json()
    page2 = client.get("/admin/audit", headers=admin, params={"limit": 2, "before_id": page1[-1]["id"]}).json()
    assert len(page1) == 2 and page2 and max(r["id"] for r in page2) < min(r["id"] for r in page1)
    by_user = client.get("/admin/audit", headers=admin, params={"user_id": page1[0]["user_id"]}).json()
    assert all(r["user_id"] == page1[0]["user_id"] for r in by_user)
    assert client.get("/admin/audit", headers=admin, params={"limit": 0}).status_code == 422


def test_document_upload_and_delete_are_logged(client, login, upload):
    admin = login("acme", "admin@acme.com")
    doc_id = upload(admin, "vpn.txt", b"vpn text", access_level="admin").json()["id"]
    client.delete(f"/documents/{doc_id}", headers=admin)
    rows = {r["event_type"]: r for r in client.get("/admin/audit", headers=admin).json()
            if r["event_type"].startswith("document.")}
    assert rows["document.upload"]["resource"] == f"document:{doc_id}"
    assert rows["document.upload"]["details"]["access_level"] == "admin"
    assert rows["document.delete"]["resource"] == f"document:{doc_id}"
