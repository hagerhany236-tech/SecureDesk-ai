import logging
import os
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import document_visibility_filter
from ..audit import record_audit
from ..config import get_settings
from ..db import get_db
from ..deps import get_current_user, require_roles
from ..enums import AccessLevel, Role
from ..models import Document, User
from ..parsing import EmptyDocument, UnsupportedFileType, extract_text, file_type_for
from ..rag.embeddings import Embedder
from ..rag.providers import get_embedder, get_vector_store
from ..rag.service import index_document
from ..rag.vectorstore import VectorStore
from ..schemas import DocumentDetail, DocumentOut

router = APIRouter(prefix="/documents", tags=["documents"])
uploader = require_roles(Role.ADMIN, Role.IT_STAFF)
log = logging.getLogger("securedesk.documents")


def _visible_doc_or_404(db: Session, user: User, doc_id: int) -> Document:
    # Foreign-tenant and hidden documents are indistinguishable from missing ones.
    doc = db.scalar(select(Document).where(Document.id == doc_id, document_visibility_filter(user)))
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return doc


@router.post("", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile = File(...),
    access_level: AccessLevel = Form(AccessLevel.TENANT),
    team: str | None = Form(None),
    user: User = Depends(uploader),
    db: Session = Depends(get_db),
    store: VectorStore = Depends(get_vector_store),
    embedder: Embedder = Depends(get_embedder),
):
    settings = get_settings()
    filename = os.path.basename(file.filename or "")
    if not filename:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Filename is required")

    # Access-policy rules
    team = (team or "").strip() or None
    if access_level == AccessLevel.TEAM:
        if team is None:
            raise HTTPException(422, "team is required for team documents")
    else:
        team = None
    if user.role == Role.IT_STAFF.value:
        if access_level == AccessLevel.ADMIN:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins can create admin-only documents")
        if access_level == AccessLevel.TEAM and team != user.team:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You can only create documents for your own team")

    try:
        file_type = file_type_for(filename)
    except UnsupportedFileType as e:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(e))

    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "File too large")

    try:
        text = extract_text(file_type, data)
    except EmptyDocument as e:
        raise HTTPException(422, str(e))
    except Exception:
        raise HTTPException(422, "Could not parse the file")

    tenant_dir = os.path.join(settings.upload_dir, str(user.tenant_id))
    os.makedirs(tenant_dir, exist_ok=True)
    storage_path = os.path.join(tenant_dir, f"{uuid.uuid4().hex}.{file_type}")
    with open(storage_path, "wb") as f:
        f.write(data)

    doc = Document(
        tenant_id=user.tenant_id,  # from the authenticated user, never from the request
        uploaded_by=user.id,
        filename=filename,
        file_type=file_type,
        size_bytes=len(data),
        access_level=access_level.value,
        team=team,
        storage_path=storage_path,
        text_content=text,
    )
    db.add(doc)
    db.flush()  # assigns doc.id without committing

    # Index BEFORE committing: if the vector store is down, nothing is half-saved.
    try:
        await run_in_threadpool(
            index_document, store, embedder, settings,
            tenant_id=doc.tenant_id, doc_id=doc.id, filename=doc.filename,
            access_level=doc.access_level, team=doc.team, text=text,
        )
        db.commit()
    except Exception:
        log.exception("indexing/commit failed for upload; rolling back")
        db.rollback()
        try:
            os.remove(storage_path)
        except OSError:
            pass
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Indexing service unavailable. Nothing was saved.")
    record_audit(db, event_type="document.upload", outcome="success", tenant_id=doc.tenant_id, user_id=user.id,
                 resource=f"document:{doc.id}", details={"filename": doc.filename, "access_level": doc.access_level,
                                                         "team": doc.team}, commit=True)
    return doc


@router.get("", response_model=list[DocumentOut])
def list_documents(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    stmt = select(Document).where(document_visibility_filter(user)).order_by(Document.id.desc())
    return db.scalars(stmt).all()


@router.get("/{doc_id}", response_model=DocumentDetail)
def get_document(doc_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    doc = _visible_doc_or_404(db, user, doc_id)
    out = DocumentDetail.model_validate(doc, from_attributes=True)
    out.text_preview = doc.text_content[:500]
    out.text_length = len(doc.text_content)
    return out


@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    doc_id: int,
    user: User = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_db),
    store: VectorStore = Depends(get_vector_store),
    embedder: Embedder = Depends(get_embedder),
):
    doc = _visible_doc_or_404(db, user, doc_id)
    # Vectors first: if this fails the document stays (and stays consistent); a deleted
    # document must never remain retrievable.
    try:
        store.delete_document(doc.tenant_id, doc.id, embedder.dim)
    except Exception:
        log.exception("vector deletion failed")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Index unavailable; document was not deleted")
    path, doc_id_, filename_ = doc.storage_path, doc.id, doc.filename
    db.delete(doc)
    record_audit(db, event_type="document.delete", outcome="success", tenant_id=user.tenant_id, user_id=user.id,
                 resource=f"document:{doc_id_}", details={"filename": filename_})
    db.commit()
    try:
        os.remove(path)
    except OSError:
        pass
