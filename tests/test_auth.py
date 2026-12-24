import jwt

from tests.conftest import PASSWORD


def test_login_and_me(client, login):
    h = login("acme", "admin@acme.com")
    me = client.get("/auth/me", headers=h).json()
    assert me["role"] == "admin"
    assert me["tenant"]["slug"] == "acme"


def test_login_is_case_insensitive_on_tenant_and_email(client):
    r = client.post("/auth/login", json={"tenant": "ACME", "email": "Admin@Acme.com", "password": PASSWORD})
    assert r.status_code == 200


def test_wrong_password_unknown_user_and_wrong_tenant_all_401(client):
    for body in [
        {"tenant": "acme", "email": "admin@acme.com", "password": "wrong-password"},
        {"tenant": "acme", "email": "nobody@acme.com", "password": PASSWORD},
        {"tenant": "globex", "email": "admin@acme.com", "password": PASSWORD},  # acme user, globex tenant
        {"tenant": "nope", "email": "admin@acme.com", "password": PASSWORD},
    ]:
        assert client.post("/auth/login", json=body).status_code == 401


def test_protected_routes_require_token(client):
    assert client.get("/auth/me").status_code == 401
    assert client.get("/documents").status_code == 401
    assert client.get("/admin/users").status_code == 401


def test_token_signed_with_wrong_key_rejected(client):
    forged = jwt.encode({"sub": "1", "tenant_id": 1, "role": "admin", "exp": 9999999999}, "x" * 40, "HS256")
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_token_with_forged_tenant_claim_rejected(client):
    from app.config import get_settings

    s = get_settings()
    # Real acme admin (id 1) but claiming the other tenant's id
    forged = jwt.encode(
        {"sub": "1", "tenant_id": 2, "role": "admin", "exp": 9999999999}, s.secret_key, "HS256"
    )
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_deactivated_user_loses_access_immediately(client, login):
    admin = login("acme", "admin@acme.com")
    emp = login("acme", "emp.eng@acme.com")
    users = client.get("/admin/users", headers=admin).json()
    emp_id = next(u["id"] for u in users if u["email"] == "emp.eng@acme.com")
    assert client.patch(f"/admin/users/{emp_id}", headers=admin, json={"is_active": False}).status_code == 200
    assert client.get("/auth/me", headers=emp).status_code == 401


def test_role_change_invalidates_old_token(client, login):
    admin = login("acme", "admin@acme.com")
    it = login("acme", "it@acme.com")
    users = client.get("/admin/users", headers=admin).json()
    it_id = next(u["id"] for u in users if u["email"] == "it@acme.com")
    client.patch(f"/admin/users/{it_id}", headers=admin, json={"role": "employee"})
    assert client.get("/auth/me", headers=it).status_code == 401
