"""Loads the evaluation dataset into the running application stack (database + vector index)."""
import time
from dataclasses import dataclass, field

from qdrant_client.http import models as qm
from sqlalchemy import select

from app.config import get_settings
from app.db import Base, SessionLocal, engine
from app.models import Document, Tenant, User
from app.rag.providers import get_embedder, get_vector_store
from app.rag.service import index_document, retrieve
from app.seed import seed

from . import dataset as ds
from .oracle import can_access


@dataclass
class Ctx:
    data: dict
    settings: object
    embedder: object
    store: object
    users: dict = field(default_factory=dict)       # email -> User (detached ORM object)
    user_rec: dict = field(default_factory=dict)    # email -> dataset record (for the oracle)
    doc_rec: dict = field(default_factory=dict)     # key -> dataset record
    id_by_key: dict = field(default_factory=dict)
    key_by_id: dict = field(default_factory=dict)
    index_seconds: float = 0.0
    chunks: int = 0

    @property
    def questions(self):
        return self.data["questions"]


def load_corpus(password: str = "Passw0rd!demo") -> Ctx:
    """Create tables, seed the two demo companies, insert the corpus and index it (production code path)."""
    data = ds.build()
    Base.metadata.create_all(engine)
    settings, embedder, store = get_settings(), get_embedder(), get_vector_store()
    ctx = Ctx(data=data, settings=settings, embedder=embedder, store=store)
    with SessionLocal() as db:
        seed(db, password)
        tenants = {t.slug: t for t in db.scalars(select(Tenant)).all()}
        admins = {u.tenant_id: u for u in db.scalars(select(User).where(User.role == "admin")).all()}
        existing = {d.filename: d for d in db.scalars(select(Document)).all()}
        t0 = time.perf_counter()
        for rec in data["docs"]:
            fname = rec["key"].replace("/", "__") + ".txt"
            row = existing.get(fname)
            tenant = tenants[rec["tenant"]]
            if row is None:
                row = Document(tenant_id=tenant.id, uploaded_by=admins[tenant.id].id, filename=fname, file_type="txt",
                               size_bytes=len(rec["text"]), access_level=rec["access"], team=rec["team"],
                               storage_path="eval-dataset", text_content=rec["text"])
                db.add(row)
                db.flush()
            ctx.id_by_key[rec["key"]], ctx.key_by_id[row.id], ctx.doc_rec[rec["key"]] = row.id, rec["key"], rec
            store.delete_document(row.tenant_id, row.id, embedder.dim)
            ctx.chunks += index_document(store, embedder, settings, tenant_id=row.tenant_id, doc_id=row.id,
                                         filename=row.filename, access_level=row.access_level, team=row.team,
                                         text=rec["text"])
        ctx.index_seconds = time.perf_counter() - t0
        db.commit()
        for u in db.scalars(select(User)).all():
            ctx.users[u.email] = u
    for rec in data["users"]:
        ctx.user_rec[rec["email"]] = rec
    return ctx


# ---------------------------------------------------------------------------- search functions
def acl_search(ctx: Ctx, store=None):
    """The production retrieval path (Qdrant ACL filter + SQL re-check)."""
    store = store or ctx.store

    def search(email: str, question: str, k: int):
        with SessionLocal() as db:
            hits = retrieve(db, store, ctx.embedder, ctx.users[email], question, k)
        return [(ctx.key_by_id.get(h.doc_id, f"?{h.doc_id}"), h.chunk_index, h.score) for h in hits]

    return search


def tenant_only_search(ctx: Ctx):
    """E1 baseline: isolate companies, but ignore team / admin-only restrictions inside a company."""

    def search(email: str, question: str, k: int):
        flt = qm.Filter(must=[qm.FieldCondition(key="tenant_id", match=qm.MatchValue(value=ctx.users[email].tenant_id))])
        hits = ctx.store.search(ctx.embedder.embed_query(question), flt, k, ctx.embedder.dim)
        return [(ctx.key_by_id.get(h.doc_id, f"?{h.doc_id}"), h.chunk_index, h.score) for h in hits]

    return search


def vector_layer_search(ctx: Ctx):
    """Defence layer 1 on its own: the Qdrant ACL filter WITHOUT the SQL re-check."""
    from app.rag.vectorstore import qdrant_acl_filter

    def search(email: str, question: str, k: int):
        hits = ctx.store.search(ctx.embedder.embed_query(question), qdrant_acl_filter(ctx.users[email]), k, ctx.embedder.dim)
        return [(ctx.key_by_id.get(h.doc_id, f"?{h.doc_id}"), h.chunk_index, h.score) for h in hits]

    return search
