import logging
import re
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import document_visibility_filter
from ..config import Settings
from ..llm import LLMClient, LLMError, LLMResult
from ..models import Document, LLMCall, User
from ..schemas import ChatResponse, Citation, TraceHit, Usage
from .chunking import chunk_text
from .embeddings import Embedder
from .prompts import INSUFFICIENT, SYSTEM_PROMPT, build_user_prompt
from .vectorstore import ChunkRecord, Hit, VectorStore, qdrant_acl_filter

log = logging.getLogger("securedesk.rag")

REFUSAL_TEXT = (
    "I couldn't find this in the documents you have access to. "
    "Try rephrasing your question, or contact IT support."
)
_CITE = re.compile(r"\[(\d+)\]")


# ---------------------------------------------------------------- ingestion
def index_document(
    store: VectorStore,
    embedder: Embedder,
    settings: Settings,
    *,
    tenant_id: int,
    doc_id: int,
    filename: str,
    access_level: str,
    team: str | None,
    text: str,
) -> int:
    chunks = chunk_text(text, settings.chunk_strategy, settings.chunk_size, settings.chunk_overlap)
    if not chunks:
        return 0
    vectors = embedder.embed_documents(chunks)
    records = [
        ChunkRecord(tenant_id, doc_id, i, filename, access_level, team, c) for i, c in enumerate(chunks)
    ]
    store.upsert(records, vectors, embedder.dim)
    return len(chunks)


# ---------------------------------------------------------------- retrieval
def retrieve(
    db: Session, store: VectorStore, embedder: Embedder, user: User, query: str, top_k: int
) -> list[Hit]:
    """Vector search restricted by the ACL filter, then re-checked against the SQL rule.

    The Qdrant filter does the real work; the SQL re-check is defence in depth, so a stale or
    wrongly-labelled vector (e.g. a document deleted from Postgres) can never be returned."""
    hits = store.search(embedder.embed_query(query), qdrant_acl_filter(user), top_k, embedder.dim)
    if not hits:
        return []
    ids = {h.doc_id for h in hits}
    allowed = set(
        db.scalars(select(Document.id).where(Document.id.in_(ids), document_visibility_filter(user))).all()
    )
    return [h for h in hits if h.doc_id in allowed]


# ---------------------------------------------------------------- answering
def _logged_llm_call(db: Session, user: User, llm: LLMClient, system: str, prompt: str) -> LLMResult:
    started = time.monotonic()
    try:
        result = llm.complete(system, prompt)
    except LLMError as e:
        latency = int((time.monotonic() - started) * 1000)
        db.add(
            LLMCall(
                tenant_id=user.tenant_id, user_id=user.id, provider=llm.provider_name, model=llm.model,
                status="error", latency_ms=latency, attempts=e.attempts, error=str(e)[:300],
            )
        )
        db.commit()
        log.warning("llm_call provider=%s model=%s status=error latency_ms=%d error=%s",
                    llm.provider_name, llm.model, latency, e)
        raise
    db.add(
        LLMCall(
            tenant_id=user.tenant_id, user_id=user.id, provider=llm.provider_name, model=result.model,
            status="ok", latency_ms=result.latency_ms, prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens, attempts=result.attempts,
        )
    )
    db.commit()
    log.info("llm_call provider=%s model=%s status=ok latency_ms=%d prompt_tokens=%s completion_tokens=%s",
             llm.provider_name, result.model, result.latency_ms, result.prompt_tokens, result.completion_tokens)
    return result


def _refusal(reason: str, trace: list[TraceHit], usage: Usage | None = None) -> ChatResponse:
    return ChatResponse(
        type="refusal", answered=False, answer=REFUSAL_TEXT, refusal_reason=reason, citations=[],
        retrieval_trace=trace, usage=usage,
    )


def answer_question(
    db: Session,
    user: User,
    store: VectorStore,
    embedder: Embedder,
    llm: LLMClient,
    settings: Settings,
    question: str,
) -> ChatResponse:
    all_hits = retrieve(db, store, embedder, user, question, settings.retrieval_top_k)
    used = [h for h in all_hits if h.score >= settings.min_relevance_score]
    used_keys = {(h.doc_id, h.chunk_index) for h in used}
    trace = [
        TraceHit(doc_id=h.doc_id, filename=h.filename, chunk_index=h.chunk_index,
                 score=round(h.score, 4), used=(h.doc_id, h.chunk_index) in used_keys)
        for h in all_hits
    ]

    if not used:  # nothing authorized and relevant → don't even call the model
        return _refusal("no_authorized_sources", trace)

    result = _logged_llm_call(db, user, llm, SYSTEM_PROMPT, build_user_prompt(question, used))
    usage = Usage(model=result.model, prompt_tokens=result.prompt_tokens,
                  completion_tokens=result.completion_tokens, latency_ms=result.latency_ms)
    text = result.text.strip()

    if text.startswith(INSUFFICIENT):
        return _refusal("model_insufficient_context", trace, usage)

    cited: list[int] = []
    for m in _CITE.finditer(text):
        n = int(m.group(1))
        if 1 <= n <= len(used) and n not in cited:
            cited.append(n)
    if not cited:  # E5: answers without a valid citation are not accepted
        return _refusal("no_valid_citations", trace, usage)

    citations = [
        Citation(n=n, doc_id=used[n - 1].doc_id, filename=used[n - 1].filename,
                 chunk_index=used[n - 1].chunk_index, snippet=used[n - 1].text[:300],
                 score=round(used[n - 1].score, 4))
        for n in cited
    ]
    return ChatResponse(type="answer", answered=True, answer=text, refusal_reason=None, citations=citations,
                        retrieval_trace=trace, usage=usage)
