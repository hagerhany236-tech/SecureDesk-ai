import logging

import csv
import io
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..deps import require_roles
from ..enums import Role
from ..audit import record_audit
from ..models import AuditEvent, Document, LLMCall, User
from ..rag.embeddings import Embedder
from ..rag.providers import get_embedder, get_vector_store
from ..rag.service import index_document
from ..rag.vectorstore import VectorStore
from ..schemas import AuditEventOut, LLMCallOut, LLMUsageResponse, LLMUsageTotals, ReindexResponse

router = APIRouter(prefix="/admin", tags=["admin"])
log = logging.getLogger("securedesk.ops")
admin_only = require_roles(Role.ADMIN)


@router.post("/reindex", response_model=ReindexResponse)
def reindex(
    admin: User = Depends(admin_only),
    db: Session = Depends(get_db),
    store: VectorStore = Depends(get_vector_store),
    embedder: Embedder = Depends(get_embedder),
):
    """Re-chunk and re-embed every document of the admin's tenant (e.g. after changing the
    chunking strategy or embedding model, or for documents uploaded before Week 2)."""
    settings = get_settings()
    docs = db.scalars(select(Document).where(Document.tenant_id == admin.tenant_id)).all()
    total = 0
    try:
        for d in docs:
            store.delete_document(d.tenant_id, d.id, embedder.dim)
            total += index_document(
                store, embedder, settings, tenant_id=d.tenant_id, doc_id=d.id, filename=d.filename,
                access_level=d.access_level, team=d.team, text=d.text_content,
            )
    except Exception:
        log.exception("reindex failed")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Indexing service unavailable")
    record_audit(db, event_type="admin.reindex", outcome="success", tenant_id=admin.tenant_id, user_id=admin.id,
                 details={"documents": len(docs), "chunks": total}, commit=True)
    return ReindexResponse(documents=len(docs), chunks=total)


@router.get("/llm-usage", response_model=LLMUsageResponse)
def llm_usage(admin: User = Depends(admin_only), db: Session = Depends(get_db)):
    scope = LLMCall.tenant_id == admin.tenant_id
    calls, errors, pt, ct, avg = db.execute(
        select(
            func.count(LLMCall.id),
            func.coalesce(func.sum(case((LLMCall.status == "error", 1), else_=0)), 0),
            func.coalesce(func.sum(LLMCall.prompt_tokens), 0),
            func.coalesce(func.sum(LLMCall.completion_tokens), 0),
            func.avg(LLMCall.latency_ms),
        ).where(scope)
    ).one()
    recent = db.scalars(select(LLMCall).where(scope).order_by(LLMCall.id.desc()).limit(50)).all()
    return LLMUsageResponse(
        totals=LLMUsageTotals(
            calls=calls, errors=int(errors), prompt_tokens=int(pt), completion_tokens=int(ct),
            avg_latency_ms=float(avg) if avg is not None else None,
        ),
        recent=[LLMCallOut.model_validate(r) for r in recent],
    )


@router.get("/audit", response_model=list[AuditEventOut])
def audit_log(
    admin: User = Depends(admin_only),
    db: Session = Depends(get_db),
    event_type: str | None = Query(default=None, max_length=40),
    outcome: str | None = Query(default=None, max_length=12),
    user_id: int | None = None,
    before_id: int | None = Query(default=None, description="Pagination cursor: return events older than this id"),
    limit: int = Query(default=50, ge=1, le=200),
):
    """Read-only audit trail for the admin's own tenant, newest first."""
    stmt = select(AuditEvent).where(AuditEvent.tenant_id == admin.tenant_id)
    if event_type:
        stmt = stmt.where(AuditEvent.event_type == event_type)
    if outcome:
        stmt = stmt.where(AuditEvent.outcome == outcome)
    if user_id is not None:
        stmt = stmt.where(AuditEvent.user_id == user_id)
    if before_id is not None:
        stmt = stmt.where(AuditEvent.id < before_id)
    return db.scalars(stmt.order_by(AuditEvent.id.desc()).limit(limit)).all()


def _csv_safe(value) -> str:
    """Neutralise spreadsheet formula injection: cells starting with = + - @ are prefixed with a quote."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@router.get("/audit/export")
def audit_export(
    admin: User = Depends(admin_only),
    db: Session = Depends(get_db),
    event_type: str | None = Query(default=None, max_length=40),
    outcome: str | None = Query(default=None, max_length=12),
    user_id: int | None = None,
):
    """CSV export of the admin's tenant audit trail (newest first, at most 10,000 rows)."""
    stmt = (
        select(AuditEvent, User.email)
        .outerjoin(User, User.id == AuditEvent.user_id)
        .where(AuditEvent.tenant_id == admin.tenant_id)
    )
    if event_type:
        stmt = stmt.where(AuditEvent.event_type == event_type)
    if outcome:
        stmt = stmt.where(AuditEvent.outcome == outcome)
    if user_id is not None:
        stmt = stmt.where(AuditEvent.user_id == user_id)
    rows = db.execute(stmt.order_by(AuditEvent.id.desc()).limit(10000)).all()

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "created_at", "event_type", "outcome", "user_id", "user_email", "tool", "resource", "details"])
    for ev, email in rows:
        w.writerow([ev.id, ev.created_at.isoformat() if ev.created_at else "", _csv_safe(ev.event_type),
                    _csv_safe(ev.outcome), ev.user_id or "", _csv_safe(email), _csv_safe(ev.tool),
                    _csv_safe(ev.resource), _csv_safe(json.dumps(ev.details, ensure_ascii=False, sort_keys=True))])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'})
