def test_admin_creates_user_in_own_tenant_only(client, login):
    admin = login("acme", "admin@acme.com")
    r = client.post(
        "/admin/users",
        headers=admin,
        json={"email": "New.User@acme.com", "full_name": "New", "password": "longenough1", "team": "sales"},
    )
    assert r.status_code == 201
    assert r.json()["email"] == "new.user@acme.com"
    # new user can log in to acme, not globex
    ok = client.post("/auth/login", json={"tenant": "acme", "email": "new.user@acme.com", "password": "longenough1"})
    bad = client.post("/auth/login", json={"tenant": "globex", "email": "new.user@acme.com", "password": "longenough1"})
    assert ok.status_code == 200 and bad.status_code == 401


def test_same_email_allowed_in_different_tenants_but_not_twice_in_one(client, login):
    a = login("acme", "admin@acme.com")
    g = login("globex", "admin@globex.com")
    body = {"email": "shared@corp.com", "full_name": "S", "password": "longenough1"}
    assert client.post("/admin/users", headers=a, json=body).status_code == 201
    assert client.post("/admin/users", headers=g, json=body).status_code == 201
    assert client.post("/admin/users", headers=a, json=body).status_code == 409


def test_user_list_is_tenant_scoped(client, login):
    users = client.get("/admin/users", headers=login("acme", "admin@acme.com")).json()
    assert len(users) == 4
    assert all(u["email"].endswith("@acme.com") for u in users)


def test_admin_cannot_modify_other_tenants_users(client, login):
    a = login("acme", "admin@acme.com")
    g = login("globex", "admin@globex.com")
    globex_users = client.get("/admin/users", headers=g).json()
    target = globex_users[0]["id"]
    assert client.patch(f"/admin/users/{target}", headers=a, json={"is_active": False}).status_code == 404


def test_non_admins_cannot_use_admin_endpoints(client, login):
    for email in ["it@acme.com", "emp.eng@acme.com"]:
        h = login("acme", email)
        assert client.get("/admin/users", headers=h).status_code == 403
        r = client.post("/admin/users", headers=h, json={"email": "x@acme.com", "full_name": "x", "password": "longenough1"})
        assert r.status_code == 403


def test_admin_cannot_demote_self(client, login):
    a = login("acme", "admin@acme.com")
    me = client.get("/auth/me", headers=a).json()
    assert client.patch(f"/admin/users/{me['id']}", headers=a, json={"role": "employee"}).status_code == 400
