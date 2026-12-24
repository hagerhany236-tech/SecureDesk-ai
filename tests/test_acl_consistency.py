"""The SQL visibility rule (app/access.py) and the Qdrant filter must agree for every user."""
from sqlalchemy import select

from app.access import document_visibility_filter
from app.db import SessionLocal
from app.models import Document, User
from app.rag.providers import get_embedder, get_vector_store
from app.rag.vectorstore import qdrant_acl_filter


def test_sql_and_qdrant_visibility_match_for_every_user(login, upload):
    for tenant, admin_email in [("acme", "admin@acme.com"), ("globex", "admin@globex.com")]:
        admin = login(tenant, admin_email)
        for level, team in [("tenant", None), ("admin", None), ("team", "engineering"),
                            ("team", "sales"), ("team", "it"), ("team", "finance")]:
            r = upload(admin, f"{level}-{team}.txt", b"alpha shared keyword document", access_level=level, team=team)
            assert r.status_code == 201

    store, embedder = get_vector_store(), get_embedder()
    query_vec = embedder.embed_query("alpha shared keyword document")
    with SessionLocal() as db:
        users = db.scalars(select(User)).all()
        assert len(users) == 8
        for u in users:
            sql_ids = set(db.scalars(select(Document.id).where(document_visibility_filter(u))).all())
            qdrant_ids = {h.doc_id for h in store.search(query_vec, qdrant_acl_filter(u), 100, embedder.dim)}
            assert sql_ids == qdrant_ids, f"mismatch for {u.email}"
            assert sql_ids, f"{u.email} should see at least the tenant-wide doc"
