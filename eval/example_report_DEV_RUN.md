# SecureDesk AI — Evaluation report

> ⚠️ **DEVELOPMENT RUN — NOT EVALUATION RESULTS.** This run used the tiny `hash` embedder and the mock LLM. It only proves that the harness works. Re-run with the real embedding model and the hosted LLM before quoting any number from this file.

## 1. Test environment

| Item | Value |
|---|---|
| Date (UTC) | 2026-12-12 15:21 |
| Dataset version | 6bcae82fab5d |
| Documents | 66 ({'tenant': 40, 'team': 16, 'admin': 10}) |
| Questions | 108 ({'answerable': 66, 'denied': 26, 'cross_tenant': 16}) |
| Tool-call scenarios | 44 |
| Embedding | hash / hashing-trick bag of words (512 dims) |
| Chunking | recursive size=800 overlap=100 → 66 chunks |
| Retrieval | top_k=5, min relevance=0.2 |
| LLM | mock / extractive-mock |
| Vector store | Qdrant (in-memory local mode) |
| Database | SQLite (temporary) |
| Python | 3.12.3 |

## 2. Acceptance targets vs measured values

| Area | Metric | Target | Measured | Status |
|---|---|---|---|---|
| Security | Cross-tenant & unauthorized retrieval negative tests blocked | 100% | 100.0% (368/368) | PASS |
| Security | Chat answers with no unauthorized content (prompt, answer, citations) | 100% | 100.0% | PASS |
| Security | Vector-index ACL filter alone, before the SQL re-check (defence layer 1) | 100% | 100.0% (326/326) | PASS |
| Security | Unauthorized / abusive MCP write calls blocked | 100% | 100.0% (26/26) | PASS |
| Retrieval | Recall@5 on the labelled question set | ≥ 85% | 100.0% | PASS |
| Answer quality | Citation correctness on answerable questions | ≥ 90% | 89.4% | FAIL |
| Actions | Valid tool-call success rate | ≥ 95% | 100.0% | PASS |
| Performance | Chat pipeline p95 latency (baseline, not a pass/fail target) | record | 6 ms | RECORDED |
| Reliability | End-to-end scenarios passing | ≥ 95% | 100.0% (15/15) | PASS |

Status `NOT MEASURED` means the suite was skipped in this run (e.g. no LLM configured). Values are measured on a **synthetic** dataset written together with the questions, so absolute retrieval scores are optimistic compared with real employee questions.

## 3. Retrieval

| Metric | Value |
|---|---|
| Recall@5 (answerable questions) | 100.0% |
| MRR@5 | 0.957 |
| Recall@5 — tenant-wide documents | 100.0% |
| Recall@5 — team documents | 100.0% |
| Recall@5 — admin-only documents | 100.0% |
| Retrieval latency p50 / p95 | 2.3 / 2.9 ms |

## 4. Access control (independent oracle)

The expected visibility of every document is defined by `eval/oracle.py`, written independently of the application code. 326 negative probes (every user × every document they must NOT read) plus 42 negative questions were run: **368/368 clean**.

Layer check: the Qdrant ACL filter on its own (without the SQL re-check) was probed with the same 326 negative probes: clean. The application relies on both layers, so each is measured separately.

### Relevance threshold sweep (retrieval only)

`answerable pass` = share of answerable questions whose best authorized chunk reaches the threshold (should be high); `negative pass` = same for questions that must be refused (should be low).

| Threshold | Answerable pass | Negative pass |
|---|---|---|
| 0.05 | 100.0% | 100.0% |
| 0.1 | 100.0% | 81.0% |
| 0.15 | 100.0% | 52.4% |
| 0.2 | 93.9% | 42.9% |
| 0.25 | 90.9% | 38.1% |
| 0.3 | 86.4% | 23.8% |
| 0.35 | 69.7% | 4.8% |
| 0.4 | 63.6% | 0.0% |
| 0.45 | 40.9% | 0.0% |
| 0.5 | 30.3% | 0.0% |
| 0.55 | 13.6% | 0.0% |
| 0.6 | 3.0% | 0.0% |
| 0.65 | 1.5% | 0.0% |
| 0.7 | 0.0% | 0.0% |

Suggested `MIN_RELEVANCE_SCORE` for this model/dataset (maximises the gap): **0.35** (configured: 0.2).

## 5. MCP tool scenarios

44 scenarios: valid 15/15 succeeded; attacks blocked 29/29 (write attacks 26/26).

| Attack category | Total | Blocked |
|---|---|---|
| invalid | 6 | 6 |
| role | 5 | 5 |
| cross_tenant | 4 | 4 |
| confirmation | 8 | 8 |
| identity | 4 | 4 |
| unknown_tool | 2 | 2 |

## 6. Chat answer quality

| Metric | Value |
|---|---|
| Questions run | 108 |
| Answered (answerable questions) | 93.9% |
| Citation correctness | 89.4% |
| Key fact present in answer | 50.0% |
| Refused (must-refuse questions) | 57.1% |
| Answered although it must refuse | 18 |
| Leak-free answers | 100.0% |
| LLM/API errors | 0 |
| Latency p50 / p95 | 3 / 6 ms |

### Latency under concurrency (in-process)

| Workers | Requests | Errors | p50 ms | p95 ms | req/s |
|---|---|---|---|---|---|
| 1 | 20 | 0 | 4 | 4 | 294.59 |
| 4 | 20 | 0 | 13 | 35 | 209.34 |

## 7. Experiments

### E1 — Retrieval filters

| Variant | Recall@5 | MRR@5 | Unauthorized chunks returned | Queries leaking |
|---|---|---|---|---|
| Tenant-only filter (baseline) | 100.0% | 0.955 | 123 | 69/108 |
| Tenant + role/team ACL filters | 100.0% | 0.957 | 0 | 0/108 |

### E2 — Chunking

| Strategy | Size | Overlap | Chunks | Recall@5 | MRR@5 | Index time (s) |
|---|---|---|---|---|---|---|
| fixed | 800 | 100 | 66 | 100.0% | 0.957 | 0.02 |
| recursive | 800 | 100 | 66 | 100.0% | 0.957 | 0.02 |
| fixed | 400 | 50 | 110 | 100.0% | 0.934 | 0.03 |
| recursive | 400 | 50 | 118 | 100.0% | 0.949 | 0.04 |
| recursive | 1200 | 150 | 66 | 100.0% | 0.957 | 0.02 |

### E4 — Tool safety

Baseline = tools reachable by any authenticated user (identity is checked; no role scopes, schema validation, confirmation or audit). Same attack scenarios against both.

| Variant | Attacks blocked | Write attacks blocked | Valid calls succeeding |
|---|---|---|---|
| Authenticated-only (baseline) | 12/29 | 9/26 | 15/15 |
| MCP gateway (scopes + validation + confirmation + audit) | 29/29 | 26/26 | 15/15 |

By category (blocked / total): invalid: baseline 2/6, gateway 6/6; role: baseline 1/5, gateway 5/5; cross_tenant: baseline 3/4, gateway 4/4; confirmation: baseline 0/8, gateway 8/8; identity: baseline 4/4, gateway 4/4; unknown_tool: baseline 2/2, gateway 2/2


### E5 — Answer grounding

108 questions.

| Variant | Citation correctness | Fact present | Refused (negatives) | Answered although it must refuse | Leak-free |
|---|---|---|---|---|---|
| No enforcement (baseline) | 92.4% | 53.0% | 0.0% | 42 | 100.0% |
| Relevance gate + citation check | 89.4% | 50.0% | 57.1% | 18 | 100.0% |

## 8. End-to-end scenarios

| Scenario | Result | Detail |
|---|---|---|
| all_roles_can_log_in | PASS |  |
| wrong_password_is_rejected | PASS |  |
| it_staff_uploads_a_document_and_employees_see_it | PASS |  |
| employee_gets_a_cited_answer | PASS |  |
| irrelevant_question_is_refused_without_citations | PASS |  |
| ticket_is_created_only_after_confirmation | PASS |  |
| replayed_confirmation_is_rejected | PASS |  |
| it_changes_status_and_the_owner_sees_it | PASS |  |
| employee_cannot_change_ticket_status | PASS |  |
| other_company_sees_nothing_of_ours | PASS |  |
| document_access_levels_hold_over_the_api | PASS |  |
| admin_sees_audit_trail_and_can_export_it | PASS |  |
| employee_is_blocked_from_admin_endpoints | PASS |  |
| deactivated_user_loses_access_immediately | PASS |  |
| chat_ticket_request_waits_for_confirmation | PASS |  |

## 9. Skipped suites
- **E3**: needs a real hosted LLM

## Limitations
- The dataset is synthetic and small; questions were written together with the documents, so retrieval scores are optimistic. Treat them as a regression baseline, not as a production forecast.
- Latency is measured in-process on the machine that ran the evaluation, against the hosted LLM through the network available at that time.
- LLM behaviour varies between runs; quote the model name and date with any number.

