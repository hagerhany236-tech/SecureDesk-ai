import io

from docx import Document as Docx


def make_docx(text: str) -> bytes:
    d = Docx()
    d.add_paragraph(text)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def make_pdf(text: str) -> bytes:
    """Build a tiny valid single-page PDF (with a correct xref table)."""
    stream = f"BT /F1 12 Tf 20 50 Td ({text}) Tj ET".encode()
    objs = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 100]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref)
    return out


# ---------- parsing ----------
def test_upload_txt_docx_pdf(client, login, upload):
    admin = login("acme", "admin@acme.com")
    for name, content, needle in [
        ("a.txt", b"hello vpn", "hello vpn"),
        ("b.docx", make_docx("onboarding guide"), "onboarding guide"),
        ("c.pdf", make_pdf("Reset your password"), "Reset your password"),
    ]:
        r = upload(admin, name, content)
        assert r.status_code == 201, r.text
        detail = client.get(f"/documents/{r.json()['id']}", headers=admin).json()
        assert needle in detail["text_preview"]


def test_unsupported_empty_and_corrupt_files(upload, login):
    admin = login("acme", "admin@acme.com")
    assert upload(admin, "x.exe", b"MZ").status_code == 415
    assert upload(admin, "empty.txt", b"   ").status_code == 422
    assert upload(admin, "bad.pdf", b"not a pdf").status_code == 422
    assert upload(admin, "bad.docx", b"not a docx").status_code == 422


def test_path_traversal_filename_is_sanitised(upload, login):
    r = upload(login("acme", "admin@acme.com"), "../../etc/evil.txt", b"hi")
    assert r.status_code == 201
    assert r.json()["filename"] == "evil.txt"


# ---------- cross-tenant isolation ----------
def test_tenant_b_cannot_see_or_touch_tenant_a_documents(client, login, upload):
    a_admin = login("acme", "admin@acme.com")
    doc_id = upload(a_admin, content=b"acme secret").json()["id"]

    for email, tenant in [("admin@globex.com", "globex"), ("emp.eng@globex.com", "globex")]:
        h = login(tenant, email)
        assert client.get("/documents", headers=h).json() == []
        assert client.get(f"/documents/{doc_id}", headers=h).status_code == 404

    g_admin = login("globex", "admin@globex.com")
    assert client.delete(f"/documents/{doc_id}", headers=g_admin).status_code == 404
    # still there for Acme
    assert client.get(f"/documents/{doc_id}", headers=a_admin).status_code == 200


def test_tenant_id_in_request_is_ignored(client, login, upload):
    g_admin = login("globex", "admin@globex.com")
    r = upload(g_admin, tenant_id="1")  # attacker tries to plant a doc in tenant 1
    assert r.status_code == 201
    a_admin = login("acme", "admin@acme.com")
    assert client.get("/documents", headers=a_admin).json() == []


def test_every_tenant_pair_isolation_for_all_access_levels(client, login, upload):
    a_admin = login("acme", "admin@acme.com")
    upload(a_admin, "t.txt", b"t", access_level="tenant")
    upload(a_admin, "team.txt", b"t", access_level="team", team="engineering")
    upload(a_admin, "adm.txt", b"t", access_level="admin")
    for email in ["admin@globex.com", "it@globex.com", "emp.eng@globex.com", "emp.sales@globex.com"]:
        assert client.get("/documents", headers=login("globex", email)).json() == []


# ---------- role / team access inside a tenant ----------
def test_access_levels_within_tenant(client, login, upload):
    admin = login("acme", "admin@acme.com")
    ids = {
        "tenant": upload(admin, "t.txt", b"x", access_level="tenant").json()["id"],
        "team": upload(admin, "e.txt", b"x", access_level="team", team="engineering").json()["id"],
        "admin": upload(admin, "a.txt", b"x", access_level="admin").json()["id"],
    }

    def visible(email):
        return {d["id"] for d in client.get("/documents", headers=login("acme", email)).json()}

    assert visible("admin@acme.com") == set(ids.values())
    assert visible("emp.eng@acme.com") == {ids["tenant"], ids["team"]}
    assert visible("emp.sales@acme.com") == {ids["tenant"]}
    assert visible("it@acme.com") == {ids["tenant"]}

    sales = login("acme", "emp.sales@acme.com")
    assert client.get(f"/documents/{ids['team']}", headers=sales).status_code == 404
    assert client.get(f"/documents/{ids['admin']}", headers=sales).status_code == 404


# ---------- upload permissions ----------
def test_employee_cannot_upload_or_delete(client, login, upload):
    admin = login("acme", "admin@acme.com")
    doc_id = upload(admin).json()["id"]
    emp = login("acme", "emp.eng@acme.com")
    assert upload(emp).status_code == 403
    assert client.delete(f"/documents/{doc_id}", headers=emp).status_code == 403


def test_it_staff_upload_rules(client, login, upload):
    it = login("acme", "it@acme.com")
    assert upload(it, access_level="tenant").status_code == 201
    assert upload(it, access_level="admin").status_code == 403
    assert upload(it, access_level="team", team="sales").status_code == 403
    assert upload(it, access_level="team", team="it").status_code == 201
    assert client.delete("/documents/1", headers=it).status_code == 403


def test_team_document_requires_team(login, upload):
    assert upload(login("acme", "admin@acme.com"), access_level="team").status_code == 422


def test_admin_delete_removes_document(client, login, upload):
    admin = login("acme", "admin@acme.com")
    doc_id = upload(admin).json()["id"]
    assert client.delete(f"/documents/{doc_id}", headers=admin).status_code == 204
    assert client.get(f"/documents/{doc_id}", headers=admin).status_code == 404
