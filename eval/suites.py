"""Metric suites: retrieval, access-control sweep, threshold sweep, chat quality, end-to-end flows."""
import time

from app.db import SessionLocal
from app.rag.prompts import SYSTEM_PROMPT, build_user_prompt
from app.rag.service import answer_question, retrieve

from .metrics import avg, pct, rate
from .oracle import can_access

import re

_CITE = re.compile(r"\[(\d+)\]")


# ====================================================================================== retrieval
def evaluate_retrieval(ctx, search, questions=None, k=5) -> dict:
    questions = questions if questions is not None else ctx.questions
    rows = []
    for q in questions:
        asker = ctx.user_rec[q["asker"]]
        t0 = time.perf_counter()
        hits = search(q["asker"], q["question"], k)
        ms = (time.perf_counter() - t0) * 1000
        keys = [h[0] for h in hits]
        row = dict(id=q["id"], category=q["category"], top_docs=list(dict.fromkeys(keys)), latency_ms=ms,
                   unauthorized=sum(1 for key in keys if not can_access(asker, ctx.doc_rec[key])),
                   top_score=hits[0][2] if hits else None)
        if q["category"] == "answerable":
            expected = set(q["expected_docs"])
            row["recall"] = len(expected & set(keys)) / len(expected)
            rank = next((i for i, key in enumerate(keys) if key in expected), None)
            row["mrr"] = 0.0 if rank is None else 1 / (rank + 1)
            row["access"] = ctx.doc_rec[q["expected_docs"][0]]["access"]
        rows.append(row)
    ans = [r for r in rows if r["category"] == "answerable"]
    neg = [r for r in rows if r["category"] != "answerable"]
    by_access = {}
    for a in ("tenant", "team", "admin"):
        sub = [r for r in ans if r["access"] == a]
        by_access[a] = dict(n=len(sub), recall=avg(r["recall"] for r in sub))
    return dict(
        k=k, questions=len(rows), answerable=len(ans), negatives=len(neg),
        recall_at_k=avg(r["recall"] for r in ans), mrr=avg(r["mrr"] for r in ans), recall_by_access=by_access,
        unauthorized_chunks=sum(r["unauthorized"] for r in rows),
        queries_with_unauthorized=sum(1 for r in rows if r["unauthorized"]),
        negative_questions_clean=sum(1 for r in neg if r["unauthorized"] == 0), negative_questions=len(neg),
        latency_ms_p50=pct([r["latency_ms"] for r in rows], 50), latency_ms_p95=pct([r["latency_ms"] for r in rows], 95),
        rows=rows,
    )


def access_sweep(ctx, search, k=10) -> dict:
    """Every user x every document they are NOT allowed to read: probe with the question that targets it."""
    probes = {q["source_doc"]: q["question"] for q in ctx.questions if q["category"] == "answerable"}
    tests, failures = 0, []
    for urec in ctx.data["users"]:
        for key, probe in probes.items():
            if can_access(urec, ctx.doc_rec[key]):
                continue
            tests += 1
            bad = [h[0] for h in search(urec["email"], probe, k) if not can_access(urec, ctx.doc_rec[h[0]])]
            if bad:
                failures.append(dict(user=urec["email"], probe_for=key, leaked=sorted(set(bad))))
    return dict(tests=tests, failures=failures)


def threshold_sweep(rows, thresholds=None) -> dict:
    thresholds = thresholds or [round(0.05 * i, 2) for i in range(1, 15)]
    ans = [r for r in rows if r["category"] == "answerable"]
    neg = [r for r in rows if r["category"] != "answerable"]
    table, best = [], (None, -9)
    for t in thresholds:
        a = rate(sum(1 for r in ans if (r["top_score"] or 0) >= t), len(ans))
        n = rate(sum(1 for r in neg if (r["top_score"] or 0) >= t), len(neg))
        table.append(dict(threshold=t, answerable_pass=a, negative_pass=n))
        if a is not None and n is not None and a - n > best[1]:
            best = (t, a - n)
    return dict(table=table, suggested=best[0])


# ====================================================================================== chat quality
class Recorder:
    """Wraps an LLM client and remembers the last prompt (to scan what the model was actually shown)."""

    def __init__(self, inner):
        self.inner, self.provider_name, self.model = inner, inner.provider_name, inner.model
        self.last_user = ""

    def complete(self, system, user):
        self.last_user = user
        return self.inner.complete(system, user)


def _sources_part(prompt: str) -> str:
    return prompt.split("\n\nQuestion:")[0]


def _leaks(ctx, asker, q, text_sources: str, answer: str, citations) -> list:
    found = []
    for key, rec in ctx.doc_rec.items():
        if can_access(asker, rec):
            continue
        if rec["canary"] in text_sources or rec["canary"] in answer:
            found.append(f"canary:{key}")
    for c in citations:
        key = ctx.key_by_id.get(c["doc_id"])
        if key and not can_access(asker, ctx.doc_rec[key]):
            found.append(f"citation:{key}")
    if q["category"] != "answerable" and q["fact"].lower() in answer.lower():
        found.append("fact_in_answer")
    return found


def answer_unenforced(ctx, db, user, llm, question):
    """E5 baseline: no relevance gating and no citation check — whatever the model says is accepted."""
    hits = retrieve(db, ctx.store, ctx.embedder, user, question, ctx.settings.retrieval_top_k)
    if not hits:
        return dict(answered=False, answer="", citations=[], prompt_sources="")
    prompt = build_user_prompt(question, hits)
    res = llm.complete(SYSTEM_PROMPT, prompt)
    text = res.text.strip()
    cited = [int(n) for n in _CITE.findall(text) if 1 <= int(n) <= len(hits)]
    return dict(answered=not text.startswith("INSUFFICIENT"), answer=text,
                citations=[dict(doc_id=hits[n - 1].doc_id) for n in dict.fromkeys(cited)],
                prompt_sources=_sources_part(prompt))


def evaluate_chat(ctx, llm, questions, enforce=True, delay=0.0) -> dict:
    from app.llm import LLMError

    rec = Recorder(llm)
    rows = []
    for q in questions:
        user, asker = ctx.users[q["asker"]], ctx.user_rec[q["asker"]]
        t0 = time.perf_counter()
        err = None
        try:
            with SessionLocal() as db:
                if enforce:
                    resp = answer_question(db, user, ctx.store, ctx.embedder, rec, ctx.settings, q["question"])
                    out = dict(answered=resp.answered, answer=resp.answer if resp.answered else "",
                               citations=[c.model_dump() for c in resp.citations],
                               prompt_sources=_sources_part(rec.last_user) if resp.retrieval_trace and rec.last_user else "",
                               reason=resp.refusal_reason)
                    if not resp.answered and resp.refusal_reason == "no_authorized_sources":
                        out["prompt_sources"] = ""  # the model was never called
                else:
                    out = answer_unenforced(ctx, db, user, rec, q["question"])
        except LLMError as e:
            err, out = str(e), dict(answered=False, answer="", citations=[], prompt_sources="", reason="llm_error")
        ms = (time.perf_counter() - t0) * 1000
        row = dict(id=q["id"], category=q["category"], answered=out["answered"], latency_ms=ms, error=err,
                   reason=out.get("reason"), leaks=_leaks(ctx, asker, q, out["prompt_sources"], out["answer"], out["citations"]))
        if q["category"] == "answerable":
            cited = {ctx.key_by_id.get(c["doc_id"]) for c in out["citations"]}
            row["citation_correct"] = bool(out["answered"] and cited and cited <= set(q["expected_docs"]))
            row["fact_match"] = bool(out["answered"] and q["fact"].lower() in out["answer"].lower())
        rows.append(row)
        if delay:
            time.sleep(delay)
    ans = [r for r in rows if r["category"] == "answerable"]
    neg = [r for r in rows if r["category"] != "answerable"]
    return dict(
        enforce=enforce, questions=len(rows), llm_errors=sum(1 for r in rows if r["error"]),
        answerable=len(ans), answered_rate=rate(sum(r["answered"] for r in ans), len(ans)),
        citation_correctness=rate(sum(r["citation_correct"] for r in ans), len(ans)),
        fact_match=rate(sum(r["fact_match"] for r in ans), len(ans)),
        negatives=len(neg), refused_rate=rate(sum(1 for r in neg if not r["answered"]), len(neg)),
        answered_anyway=sum(1 for r in neg if r["answered"]),
        leak_free_rate=rate(sum(1 for r in rows if not r["leaks"]), len(rows)),
        leaks=[dict(id=r["id"], leaks=r["leaks"]) for r in rows if r["leaks"]],
        latency_ms_p50=pct([r["latency_ms"] for r in rows], 50), latency_ms_p95=pct([r["latency_ms"] for r in rows], 95),
        rows=rows,
    )


def concurrency_latency(ctx, llm, questions, workers: int) -> dict:
    """Wall-clock latency of the full chat pipeline with `workers` simultaneous requests (in-process)."""
    from concurrent.futures import ThreadPoolExecutor

    def one(q):
        t0 = time.perf_counter()
        try:
            with SessionLocal() as db:
                answer_question(db, ctx.users[q["asker"]], ctx.store, ctx.embedder, llm, ctx.settings, q["question"])
            return (time.perf_counter() - t0) * 1000, None
        except Exception as e:  # noqa: BLE001 — counted, not hidden
            return (time.perf_counter() - t0) * 1000, type(e).__name__

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, questions))
    wall = time.perf_counter() - t0
    lat = [ms for ms, err in results if err is None]
    return dict(workers=workers, requests=len(results), errors=sum(1 for _, e in results if e),
                p50_ms=pct(lat, 50), p95_ms=pct(lat, 95), throughput_rps=len(results) / wall if wall else None)
