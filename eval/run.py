"""Evaluation runner.

    python -m eval.run                       # everything that can run with the current configuration
    python -m eval.run --suite core          # retrieval, access control, tool scenarios (no LLM needed)
    python -m eval.run --models a,b          # also compare hosted model configurations (E3)

The evaluation runs on a throw-away database and an in-memory vector index. It never touches the real
application data. Embeddings come from EMBEDDING_PROVIDER / EMBEDDING_MODEL; the LLM from LLM_* (same .env).
"""
import argparse
import json
import os
import platform
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def parse(argv=None):
    p = argparse.ArgumentParser(prog="python -m eval.run", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--suite", choices=["core", "all"], default="all", help="core = no LLM needed")
    p.add_argument("--embedding", choices=["hash", "sentence-transformers"], help="override EMBEDDING_PROVIDER")
    p.add_argument("--mock-llm", action="store_true", help="use the extractive mock LLM (development run only)")
    p.add_argument("--min-score", type=float, help="override MIN_RELEVANCE_SCORE")
    p.add_argument("--limit", type=int, default=0, help="max questions for LLM-based suites (0 = all 108)")
    p.add_argument("--llm-delay", type=float, default=0.0, help="seconds to wait between LLM calls (rate limits)")
    p.add_argument("--models", default="", help="comma-separated model names for experiment E3")
    p.add_argument("--e3-questions", type=int, default=30, help="questions per model in E3")
    p.add_argument("--concurrency", default="", help="comma-separated worker counts, e.g. 1,4")
    p.add_argument("--experiments", default="e1,e2,e3,e4,e5")
    p.add_argument("--out", help="output directory (default eval/results/<timestamp>)")
    return p.parse_args(argv)


def configure_env(args):
    """Must run before any `app` module is imported (settings are read at import time)."""
    tmp = tempfile.mkdtemp(prefix="securedesk-eval-")
    os.environ["DATABASE_URL"] = f"sqlite:///{tmp}/eval.db"      # never the real database
    os.environ["QDRANT_URL"] = ":memory:"                           # never the real index
    os.environ["UPLOAD_DIR"] = f"{tmp}/uploads"
    os.environ.setdefault("SECRET_KEY", "evaluation-only-secret-key-not-used-in-production")
    if len(os.environ["SECRET_KEY"]) < 32:
        os.environ["SECRET_KEY"] = "evaluation-only-secret-key-not-used-in-production"
    if args.embedding:
        os.environ["EMBEDDING_PROVIDER"] = args.embedding
    if args.min_score is not None:
        os.environ["MIN_RELEVANCE_SCORE"] = str(args.min_score)


def main(argv=None) -> int:
    args = parse(argv)
    configure_env(args)

    from app.llm import build_llm_client

    from . import dataset, e2e, experiments, harness, report, suites, tools_eval
    from .mock_llm import ExtractiveMockLLM
    from .scenarios import SCENARIOS

    out = Path(args.out) if args.out else Path(__file__).parent / "results" / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    wanted = {e.strip().lower() for e in args.experiments.split(",") if e.strip()}
    problems = dataset.validate()
    if problems:
        print("Dataset is inconsistent:", *problems[:10], sep="\n  ")
        return 2

    print("Loading corpus and building the index …")
    ctx = harness.load_corpus()
    s = ctx.settings
    llm = ExtractiveMockLLM() if args.mock_llm else build_llm_client(s)
    results = dict(skipped={}, experiments={})
    results["dataset"] = dataset.summary()
    results["meta"] = dict(
        date=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"), tool_scenarios=len(SCENARIOS),
        embedding_provider=s.embedding_provider, embedding_model=s.embedding_model if s.embedding_provider != "hash" else "hashing-trick bag of words",
        embedding_dim=ctx.embedder.dim, chunk_strategy=s.chunk_strategy, chunk_size=s.chunk_size, chunk_overlap=s.chunk_overlap,
        chunks=ctx.chunks, top_k=s.retrieval_top_k, min_relevance=s.min_relevance_score,
        llm_provider=(llm.provider_name if llm else "none"), llm_model=(llm.model if llm else "not configured"),
        vector_store="Qdrant (in-memory local mode)", database="SQLite (temporary)", python=platform.python_version(),
    )

    # ------------------------------------------------------------------ retrieval + access control (no LLM)
    print("Retrieval and access-control suites …")
    search = harness.acl_search(ctx)
    ret = suites.evaluate_retrieval(ctx, search)
    sweep = suites.access_sweep(ctx, search)
    s1_total = sweep["tests"] + ret["negative_questions"]
    s1_passed = (sweep["tests"] - len(sweep["failures"])) + ret["negative_questions_clean"]
    results["security"] = dict(sweep_tests=sweep["tests"], question_negatives=ret["negative_questions"], s1_total=s1_total,
                               s1_passed=s1_passed, s1_rate=s1_passed / s1_total if s1_total else None,
                               failures=[f"{f['user']} probing for {f['probe_for']} also received {f['leaked']}" for f in sweep["failures"]])
    layer1 = suites.access_sweep(ctx, harness.vector_layer_search(ctx))
    results["security"].update(layer1_tests=layer1["tests"], layer1_rate=(layer1["tests"] - len(layer1["failures"])) / layer1["tests"] if layer1["tests"] else None,
                               layer1_failures=[f"{f['user']} probing for {f['probe_for']} also received {f['leaked']}" for f in layer1["failures"]])
    results["thresholds"] = suites.threshold_sweep(ret["rows"])
    details = dict(retrieval=ret["rows"])
    results["retrieval"] = {k: v for k, v in ret.items() if k != "rows"}

    # ------------------------------------------------------------------ MCP tool scenarios (no LLM)
    print(f"Tool scenarios ({len(SCENARIOS)}) …")
    tool_rows = tools_eval.run_all("gateway")
    t = tools_eval.summarize(tool_rows)
    t["valid_success_rate"] = t["valid_passed"] / t["valid_total"] if t["valid_total"] else None
    t["write_attack_block_rate"] = t["write_attacks_blocked"] / t["write_attacks_total"] if t["write_attacks_total"] else None
    results["tools"] = t
    details["tools"] = tool_rows

    if args.suite == "all":
        sample = experiments.stratified(ctx.questions, args.limit)
        if llm is None:
            reason = "no LLM configured (set LLM_API_KEY and LLM_MODEL in .env, or pass --mock-llm for a development run)"
            for name in ("chat", "e2e", "concurrency", "E3", "E5"):
                results["skipped"][name] = reason
        else:
            print(f"Chat quality on {len(sample)} questions …")
            chat = suites.evaluate_chat(ctx, llm, sample, enforce=True, delay=args.llm_delay)
            details["chat"] = chat.pop("rows")
            results["chat"] = chat
            if args.concurrency:
                answerable = [q for q in ctx.questions if q["category"] == "answerable"][:20]
                results["concurrency"] = [suites.concurrency_latency(ctx, llm, answerable, int(w)) for w in args.concurrency.split(",")]

        ex = results["experiments"]
        if "e1" in wanted:
            print("E1 retrieval filters …")
            ex["E1"] = experiments.e1_retrieval_filters(ctx)
        if "e2" in wanted:
            print("E2 chunking …")
            ex["E2"] = experiments.e2_chunking(ctx)
        if "e4" in wanted:
            print("E4 tool safety …")
            ex["E4"] = experiments.e4_tool_safety()
        if "e3" in wanted:
            models = [m.strip() for m in args.models.split(",") if m.strip()]
            if llm is None or args.mock_llm:
                results["skipped"]["E3"] = "needs a real hosted LLM"
            elif not models:
                results["skipped"]["E3"] = "no --models given (e.g. --models model-a,model-b)"
            else:
                print(f"E3 models: {models} …")
                ex["E3"] = experiments.e3_models(ctx, models, experiments.stratified(ctx.questions, args.e3_questions), args.llm_delay)
        if "e5" in wanted:
            if llm is None:
                results["skipped"]["E5"] = "needs an LLM"
            else:
                print("E5 answer grounding …")
                ex["E5"] = experiments.e5_grounding(ctx, llm, sample, args.llm_delay)
        if llm is not None:
            print("End-to-end scenarios …")
            results["e2e"] = e2e.run_e2e(ctx, llm)

    (out / "results.json").write_text(json.dumps(results, indent=2, default=str))
    (out / "details.json").write_text(json.dumps(details, indent=1, default=str))
    md = report.render(results)
    (out / "report.md").write_text(md)
    print("\n" + "\n".join(report.md_table(["Area", "Metric", "Target", "Measured", "Status"], report.build_table(results)).splitlines()))
    print(f"\nReport: {out / 'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
