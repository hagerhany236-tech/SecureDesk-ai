from sqlalchemy import select

from app.db import SessionLocal
from app.llm import LLMError
from app.models import Document, LLMCall
from app.rag.providers import get_embedder, get_vector_store

VPN = (b"VPN troubleshooting: if the VPN client fails to connect, restart the VPN client, "
       b"check your internet, and re-enter your credentials. Contact IT if the VPN error persists.")
ADMIN_ONLY = b"Admin runbook: root password rotation procedure uses vault secret ZEBRA-9981."
ENG_ONLY = b"Engineering laptop setup: install Docker, Git and VS Code on the engineering laptop."
GLOBEX = b"Globex VPN gateway guide: configure the VPN client with GLOBEX-SECRET-TOKEN."

Q_VPN = "My VPN client fails to connect, how do I fix it?"


def seed_docs(login, upload):
    a = login("acme", "admin@acme.com")
    g = login("globex", "admin@globex.com")
    ids = {
        "vpn": upload(a, "vpn.txt", VPN, access_level="tenant").json()["id"],
        "admin": upload(a, "runbook.txt", ADMIN_ONLY, access_level="admin").json()["id"],
        "eng": upload(a, "eng.txt", ENG_ONLY, access_level="team", team="engineering").json()["id"],
        "globex": upload(g, "globex-vpn.txt", GLOBEX, access_level="tenant").json()["id"],
    }
    return a, g, ids


# ------------------------------------------------------------ search / isolation
def test_search_returns_only_authorized_chunks(client, login, upload):
    a, g, ids = seed_docs(login, upload)

    def found(headers, q):
        return {h["doc_id"] for h in client.post("/search", headers=headers, json={"query": q}).json()["hits"]}

    # acme admin sees acme docs, never globex's
    assert ids["vpn"] in found(a, Q_VPN)
    assert ids["globex"] not in found(a, "VPN gateway GLOBEX-SECRET-TOKEN configure")
    # globex only sees its own
    assert found(g, Q_VPN) == {ids["globex"]}
    # employee in engineering: tenant + own team doc, not admin-only
    eng = login("acme", "emp.eng@acme.com")
    assert ids["eng"] in found(eng, "engineering laptop Docker Git")
    assert ids["admin"] not in found(eng, "root password rotation vault secret")
    # employee in sales: not even the engineering team doc
    sales = login("acme", "emp.sales@acme.com")
    assert ids["eng"] not in found(sales, "engineering laptop Docker Git")


def test_search_requires_auth(client):
    assert client.post("/search", json={"query": "vpn"}).status_code == 401


# ------------------------------------------------------------ chat
def test_chat_answers_with_citations(client, login, upload, fake_llm):
    a, _, ids = seed_docs(login, upload)
    r = client.post("/chat", headers=a, json={"question": Q_VPN})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["answered"] is True
    assert body["refusal_reason"] is None
    assert [c["doc_id"] for c in body["citations"]] == [ids["vpn"]]
    assert body["citations"][0]["filename"] == "vpn.txt"
    assert body["retrieval_trace"][0]["used"] is True
    assert body["usage"]["model"] == "fake-model"


def test_unauthorized_and_foreign_content_never_reaches_the_llm(client, login, upload, fake_llm):
    a, g, ids = seed_docs(login, upload)
    eng = login("acme", "emp.eng@acme.com")
    # employee asks about the admin-only secret and the other tenant's secret
    for q in ["root password rotation vault secret ZEBRA", "VPN gateway GLOBEX-SECRET-TOKEN"]:
        client.post("/chat", headers=eng, json={"question": q})
    for system, user in fake_llm.calls:
        sources = user.split("\n\nQuestion:")[0]  # the question itself may echo the string
        assert "ZEBRA-9981" not in sources
        assert "GLOBEX-SECRET-TOKEN" not in sources
    # sanity: the admin legitimately gets the admin-only doc in the sources
    client.post("/chat", headers=a, json={"question": "root password rotation vault secret ZEBRA"})
    assert "ZEBRA-9981" in fake_llm.calls[-1][1].split("\n\nQuestion:")[0]


def test_refuses_without_calling_llm_when_nothing_relevant(client, login, upload, fake_llm):
    a, _, _ = seed_docs(login, upload)
    r = client.post("/chat", headers=a, json={"question": "What is on the cafeteria lunch menu on Friday?"})
    body = r.json()
    assert body["answered"] is False
    assert body["refusal_reason"] == "no_authorized_sources"
    assert body["citations"] == []
    assert fake_llm.calls == []


def test_refuses_when_model_says_insufficient(client, login, upload, fake_llm):
    a, _, _ = seed_docs(login, upload)
    fake_llm.reply = "INSUFFICIENT_CONTEXT"
    body = client.post("/chat", headers=a, json={"question": Q_VPN}).json()
    assert body["answered"] is False and body["refusal_reason"] == "model_insufficient_context"


def test_answer_without_valid_citation_is_rejected(client, login, upload, fake_llm):
    a, _, _ = seed_docs(login, upload)
    for reply in ["Just restart it.", "Restart it [7]."]:  # none / hallucinated source number
        fake_llm.reply = reply
        body = client.post("/chat", headers=a, json={"question": Q_VPN}).json()
        assert body["answered"] is False and body["refusal_reason"] == "no_valid_citations"


def test_chat_503_when_llm_not_configured(client, login):
    r = client.post("/chat", headers=login("acme", "admin@acme.com"), json={"question": "hello"})
    assert r.status_code == 503


def test_llm_failure_returns_502_and_is_logged(client, login, upload, fake_llm):
    a, _, _ = seed_docs(login, upload)
    fake_llm.error = LLMError("LLM provider returned HTTP 500", status_code=500, attempts=3)
    r = client.post("/chat", headers=a, json={"question": Q_VPN})
    assert r.status_code == 502
    assert "500" not in r.text  # provider details are not leaked to the client
    with SessionLocal() as db:
        row = db.scalars(select(LLMCall)).one()
        assert row.status == "error" and row.attempts == 3


# ------------------------------------------------------------ usage endpoint
def test_llm_usage_is_logged_and_tenant_scoped(client, login, upload, fake_llm):
    a, g, _ = seed_docs(login, upload)
    client.post("/chat", headers=a, json={"question": Q_VPN})
    client.post("/chat", headers=g, json={"question": Q_VPN})
    usage = client.get("/admin/llm-usage", headers=a).json()
    assert usage["totals"]["calls"] == 2  # one routing call + one answer call
    assert usage["totals"]["prompt_tokens"] == 240
    assert len(usage["recent"]) == 2
    assert client.get("/admin/llm-usage", headers=login("acme", "emp.eng@acme.com")).status_code == 403


# ------------------------------------------------------------ index lifecycle
def test_deleted_document_is_no_longer_retrievable(client, login, upload):
    a, _, ids = seed_docs(login, upload)
    assert client.delete(f"/documents/{ids['vpn']}", headers=a).status_code == 204
    hits = client.post("/search", headers=a, json={"query": Q_VPN}).json()["hits"]
    assert ids["vpn"] not in {h["doc_id"] for h in hits}


def test_stale_vectors_are_filtered_by_sql_recheck(client, login, upload):
    a, _, ids = seed_docs(login, upload)
    with SessionLocal() as db:  # simulate a row removed from Postgres while its vectors remain
        db.delete(db.get(Document, ids["vpn"]))
        db.commit()
    hits = client.post("/search", headers=a, json={"query": Q_VPN}).json()["hits"]
    assert ids["vpn"] not in {h["doc_id"] for h in hits}


def test_reindex_restores_search_and_is_admin_only(client, login, upload):
    a, g, ids = seed_docs(login, upload)
    get_vector_store().reset()
    assert client.post("/search", headers=a, json={"query": Q_VPN}).json()["hits"] == []
    assert client.post("/admin/reindex", headers=login("acme", "emp.eng@acme.com")).status_code == 403
    r = client.post("/admin/reindex", headers=a)
    assert r.status_code == 200 and r.json()["documents"] == 3  # acme's 3 docs only
    hits = client.post("/search", headers=a, json={"query": Q_VPN}).json()["hits"]
    assert ids["vpn"] in {h["doc_id"] for h in hits}
    # globex wasn't re-indexed by acme's admin
    assert client.post("/search", headers=g, json={"query": Q_VPN}).json()["hits"] == []


def test_upload_is_atomic_when_vector_store_is_down(client, login, upload):
    from app.main import app
    from app.rag.providers import get_vector_store as dep

    class Broken:
        def upsert(self, *a, **k):
            raise RuntimeError("qdrant down")

        def delete_document(self, *a, **k):
            raise RuntimeError("qdrant down")

    app.dependency_overrides[dep] = lambda: Broken()
    admin = login("acme", "admin@acme.com")
    assert upload(admin, "x.txt", VPN).status_code == 503
    assert client.get("/documents", headers=admin).json() == []
