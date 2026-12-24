from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from ..agent.graph import AgentDeps, run_agent
from ..audit import record_audit
from ..config import get_settings
from ..db import get_db
from ..deps import get_current_user
from ..llm import LLMClient, LLMError
from ..models import User
from ..rag.embeddings import Embedder
from ..rag.providers import get_embedder, get_llm_client, get_tool_client, get_vector_store
from ..rag.service import retrieve
from ..rag.vectorstore import VectorStore
from ..schemas import ChatRequest, ChatResponse, SearchHit, SearchRequest, SearchResponse

router = APIRouter(tags=["knowledge"])


@router.post("/search", response_model=SearchResponse)
def search(
    body: SearchRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    store: VectorStore = Depends(get_vector_store),
    embedder: Embedder = Depends(get_embedder),
):
    """Retrieval only (no LLM). Useful for debugging and for the Recall@5 evaluation."""
    top_k = body.top_k or get_settings().retrieval_top_k
    try:
        hits = retrieve(db, store, embedder, user, body.query, top_k)
    except Exception:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Search service unavailable")
    return SearchResponse(
        hits=[SearchHit(doc_id=h.doc_id, filename=h.filename, chunk_index=h.chunk_index,
                        score=round(h.score, 4), text=h.text) for h in hits]
    )


@router.post("/chat", response_model=ChatResponse)
def chat(
    body: ChatRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    store: VectorStore = Depends(get_vector_store),
    embedder: Embedder = Depends(get_embedder),
    llm: LLMClient | None = Depends(get_llm_client),
    tools=Depends(get_tool_client),
):
    """Routes the message with LangGraph: knowledge answer / clarification / confirmation request /
    read-tool result. State-changing actions are never executed here — only proposed."""
    if llm is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "LLM is not configured on the server")
    deps = AgentDeps(db=db, user=user, store=store, embedder=embedder, llm=llm,
                     settings=get_settings(), tools=tools)
    try:
        resp = run_agent(deps, body.question)
    except LLMError:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The language model request failed. Please try again.")
    record_audit(
        db, event_type="chat.query", outcome="success" if resp.type != "tool_error" else "denied",
        tenant_id=user.tenant_id, user_id=user.id,
        details={  # no question text is stored; only what was done and which documents were cited
            "intent": resp.intent, "type": resp.type, "refusal_reason": resp.refusal_reason,
            "cited_doc_ids": [c.doc_id for c in resp.citations], "question_chars": len(body.question),
        },
        commit=True,
    )
    return resp
