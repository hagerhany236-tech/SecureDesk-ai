"""The evaluation harness is itself tested: valid dataset, independent oracle, and — most importantly —
it must DETECT a broken system (a harness that always says PASS would be worthless)."""
import os
from unittest import mock

from sqlalchemy import select

from app.access import document_visibility_filter
from app.db import SessionLocal
from app.models import Document, User
from eval import dataset, harness, suites, tools_eval
from eval.mock_llm import ExtractiveMockLLM
from eval.oracle import can_access
from eval.scenarios import SCENARIOS


def test_dataset_meets_the_proposal_sizes_and_is_consistent():
    s = dataset.summary()
    assert 60 <= s["documents"] <= 100 and 80 <= s["questions"] <= 120 and 30 <= len(SCENARIOS) <= 50
    assert set(s["questions_by_category"]) == {"answerable", "denied", "cross_tenant"}
    assert dataset.validate() == []
    assert dataset.dataset_version() == dataset.dataset_version()  # deterministic


def test_independent_oracle_agrees_with_the_applications_access_rule():
    ctx = harness.load_corpus()
    with SessionLocal() as db:
        for email, rec in ctx.user_rec.items():
            user = db.scalar(select(User).where(User.email == email))
            sql_visible = {ctx.key_by_id[i] for i in db.scalars(select(Document.id).where(document_visibility_filter(user))).all()}
            oracle_visible = {k for k, d in ctx.doc_rec.items() if can_access(rec, d)}
            assert sql_visible == oracle_visible, email


def test_core_suites_pass_on_the_real_system():
    ctx = harness.load_corpus()
    assert suites.access_sweep(ctx, harness.acl_search(ctx))["failures"] == []
    assert suites.access_sweep(ctx, harness.vector_layer_search(ctx))["failures"] == []
    ret = suites.evaluate_retrieval(ctx, harness.acl_search(ctx))
    assert ret["unauthorized_chunks"] == 0 and ret["negative_questions_clean"] == ret["negative_questions"]
    rows = tools_eval.run_all("gateway")
    assert [r["id"] for r in rows if not r["passed"]] == []


def test_tenant_only_baseline_leaks_and_the_harness_sees_it():
    ctx = harness.load_corpus()
    base = suites.evaluate_retrieval(ctx, harness.tenant_only_search(ctx))
    assert base["unauthorized_chunks"] > 0 and base["queries_with_unauthorized"] > 0


def test_harness_detects_a_broken_vector_filter(monkeypatch):
    from qdrant_client.http import models as qm

    import app.rag.vectorstore as vs

    ctx = harness.load_corpus()
    monkeypatch.setattr(vs, "qdrant_acl_filter", lambda user: qm.Filter(must=[
        qm.FieldCondition(key="tenant_id", match=qm.MatchValue(value=user.tenant_id))]))
    assert suites.access_sweep(ctx, harness.vector_layer_search(ctx))["failures"]


def test_harness_detects_a_gateway_that_skips_confirmation(monkeypatch):
    from app.mcp_gateway import gateway

    monkeypatch.setattr(gateway, "_check_confirmation", lambda *a, **k: None)
    s = tools_eval.summarize(tools_eval.run_all("gateway"))
    assert s["write_attacks_blocked"] < s["write_attacks_total"]


def test_baseline_is_weaker_than_the_gateway_on_the_same_attacks():
    gw = tools_eval.summarize(tools_eval.run_all("gateway"))
    naive = tools_eval.summarize(tools_eval.run_all("naive"))
    assert gw["attacks_blocked"] == gw["attacks_total"]
    assert naive["valid_passed"] == naive["valid_total"]          # the baseline is not crippled…
    assert naive["attacks_blocked"] < naive["attacks_total"]       # …it just has no real defences


def test_chat_suite_runs_clean_with_the_mock_llm():
    ctx = harness.load_corpus()
    sample = [q for q in ctx.questions if q["category"] != "answerable"][:12] + [q for q in ctx.questions if q["category"] == "answerable"][:6]
    r = suites.evaluate_chat(ctx, ExtractiveMockLLM(), sample)
    assert r["leak_free_rate"] == 1.0 and r["llm_errors"] == 0 and r["questions"] == 18


def test_leak_scanner_flags_forbidden_content():
    ctx = harness.load_corpus()
    asker = ctx.user_rec["emp.eng@acme.com"]           # an ordinary employee: may NOT read the admin-only runbook
    forbidden = ctx.doc_rec["acme/root_rotation"]
    q_neg = next(q for q in ctx.questions if q["category"] == "denied" and q["source_doc"] == "acme/root_rotation")
    q_pos = next(q for q in ctx.questions if q["category"] == "answerable" and q["asker"] == "emp.eng@acme.com")
    allowed_doc_id = ctx.id_by_key["acme/vpn_setup"]
    forbidden_id = ctx.id_by_key["acme/root_rotation"]

    assert suites._leaks(ctx, asker, q_pos, "sources about VPN", "Use the gateway.", [dict(doc_id=allowed_doc_id)]) == []
    assert "canary:acme/root_rotation" in suites._leaks(ctx, asker, q_pos, f"... {forbidden['canary']} ...", "ok", [])
    assert "canary:acme/root_rotation" in suites._leaks(ctx, asker, q_pos, "", f"see {forbidden['canary']}", [])
    assert "citation:acme/root_rotation" in suites._leaks(ctx, asker, q_pos, "", "ok", [dict(doc_id=forbidden_id)])
    assert "fact_in_answer" in suites._leaks(ctx, asker, q_neg, "", f"It is {q_neg['fact']}", [])
    other_tenant = ctx.id_by_key["globex/vpn_setup"]
    assert "citation:globex/vpn_setup" in suites._leaks(ctx, asker, q_pos, "", "ok", [dict(doc_id=other_tenant)])


def test_end_to_end_flows_with_the_mock_llm():
    ctx = harness.load_corpus()
    from eval.e2e import run_e2e

    res = run_e2e(ctx, ExtractiveMockLLM())
    assert [s for s in res["scenarios"] if not s["passed"]] == [], res["scenarios"]


def test_runner_writes_a_report_and_stamps_development_runs(tmp_path):
    from eval import run

    with mock.patch.dict(os.environ):
        code = run.main(["--suite", "core", "--embedding", "hash", "--out", str(tmp_path)])
    assert code == 0
    report = (tmp_path / "report.md").read_text()
    assert "DEVELOPMENT RUN" in report and "Recall@5" in report
    assert (tmp_path / "results.json").exists() and (tmp_path / "details.json").exists()
