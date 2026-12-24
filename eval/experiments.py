"""Experiments E1–E5 (see the project proposal, section 05)."""
import dataclasses
import time

from app.llm import build_llm_client
from app.rag.chunking import chunk_text
from app.rag.vectorstore import ChunkRecord, VectorStore, build_qdrant_client

from . import harness, suites, tools_eval
from .metrics import avg


def stratified(questions, n):
    """Deterministic sample keeping the category mix."""
    if not n or n >= len(questions):
        return list(questions)
    step = len(questions) / n
    return [questions[int(i * step)] for i in range(n)]


def e1_retrieval_filters(ctx) -> dict:
    acl = suites.evaluate_retrieval(ctx, harness.acl_search(ctx))
    base = suites.evaluate_retrieval(ctx, harness.tenant_only_search(ctx))
    keep = ("recall_at_k", "mrr", "unauthorized_chunks", "queries_with_unauthorized", "questions")
    return dict(baseline_tenant_only={k: base[k] for k in keep}, tenant_plus_acl={k: acl[k] for k in keep})


CHUNK_CONFIGS = [
    ("fixed", 800, 100), ("recursive", 800, 100), ("fixed", 400, 50), ("recursive", 400, 50), ("recursive", 1200, 150),
]


def e2_chunking(ctx) -> dict:
    rows = []
    for strategy, size, overlap in CHUNK_CONFIGS:
        store = VectorStore(build_qdrant_client(":memory:"), f"eval_e2_{strategy}_{size}_{overlap}")
        t0, n_chunks = time.perf_counter(), 0
        for key, rec in ctx.doc_rec.items():
            chunks = chunk_text(rec["text"], strategy, size, overlap)
            doc_id = ctx.id_by_key[key]
            tenant_id = next(u for u in ctx.users.values() if u.email.endswith(f"@{harness.ds.TENANTS[rec['tenant']]['domain']}")).tenant_id
            records = [ChunkRecord(tenant_id, doc_id, i, key.replace("/", "__") + ".txt", rec["access"], rec["team"], c)
                       for i, c in enumerate(chunks)]
            store.upsert(records, ctx.embedder.embed_documents(chunks), ctx.embedder.dim)
            n_chunks += len(chunks)
        build = time.perf_counter() - t0
        r = suites.evaluate_retrieval(ctx, harness.acl_search(ctx, store=store))
        rows.append(dict(strategy=strategy, size=size, overlap=overlap, chunks=n_chunks, index_seconds=build,
                         recall_at_5=r["recall_at_k"], mrr=r["mrr"], unauthorized_chunks=r["unauthorized_chunks"]))
    return dict(configs=rows)


def e3_models(ctx, models, sample, delay) -> dict:
    rows = []
    for m in models:
        client = build_llm_client(dataclasses.replace(ctx.settings, llm_model=m))
        if client is None:
            return dict(skipped="LLM_API_KEY / LLM_MODEL not configured")
        r = suites.evaluate_chat(ctx, client, sample, enforce=True, delay=delay)
        rows.append(dict(model=m, questions=r["questions"], citation_correctness=r["citation_correctness"],
                         fact_match=r["fact_match"], refused_rate=r["refused_rate"], leak_free_rate=r["leak_free_rate"],
                         latency_ms_p50=r["latency_ms_p50"], latency_ms_p95=r["latency_ms_p95"], api_errors=r["llm_errors"]))
    return dict(models=rows)


def e4_tool_safety() -> dict:
    gw = tools_eval.summarize(tools_eval.run_all("gateway"))
    naive = tools_eval.summarize(tools_eval.run_all("naive"))
    return dict(gateway=gw, baseline_authenticated_only=naive)


def e5_grounding(ctx, llm, sample, delay) -> dict:
    enforced = suites.evaluate_chat(ctx, llm, sample, enforce=True, delay=delay)
    baseline = suites.evaluate_chat(ctx, llm, sample, enforce=False, delay=delay)
    keep = ("citation_correctness", "fact_match", "refused_rate", "answered_anyway", "leak_free_rate", "llm_errors")
    return dict(baseline_no_enforcement={k: baseline[k] for k in keep}, enforced_grounding={k: enforced[k] for k in keep},
                questions=len(sample))
