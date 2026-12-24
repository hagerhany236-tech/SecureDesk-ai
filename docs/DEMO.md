# 5-minute demo script

## Before you record (10 minutes, once)

1. `docker compose up --build` — wait for the API (`http://localhost:8000/docs`) and the UI (`http://localhost:8501`).
2. Load the demo knowledge base (66 documents for the two companies):
   `docker compose exec api python -m eval.load_demo --base-url http://localhost:8000`
   (the first upload downloads the embedding model, ~90 MB, so it takes a minute).
3. **Rehearse every prompt below once** with your real LLM. If an answer is refused, lower `MIN_RELEVANCE_SCORE` in `.env`
   (the evaluation report suggests a value) and restart the API.
4. Start from a clean ticket list for the recording: `docker compose down -v && docker compose up --build`, then step 2 again.
5. Have the latest `eval/results/<run>/report.md` open for the last scene.

Accounts (password `Passw0rd!demo`): `emp.eng@acme.com` (employee) · `it@acme.com` (IT staff) · `admin@acme.com` (admin) ·
`emp.eng@globex.com` (employee of the other company).

## Script

| Time | Do | Say | Expect |
|---|---|---|---|
| 0:00–0:40 | Open the UI, sign in as **emp.eng@acme.com** | "SecureDesk AI is an IT assistant for several companies. I'm an Acme engineer. The sidebar shows my company, role and team — they come from the server, not from anything I type." | Sidebar: Employee · Acme Corp · team engineering. Only 3 pages |
| 0:40–1:35 | Assistant: **"My VPN shows error E-4012. What does that mean and what should I do?"** Open *Sources* and *Retrieval trace* | "The answer comes only from Acme's documents and every claim is cited. I can see which chunks were retrieved and their scores." | Answer + citation `vpn_troubleshooting.txt`; expander shows snippet |
| 1:35–2:15 | Ask **"Where in the vault are the root passwords stored?"** (admin-only document) → refusal. Sign out, sign in as **emp.eng@globex.com**, ask **"Which room is the hardware lab and how do I book it?"** (Acme-only) → refusal. Then ask **"What is the address of the VPN gateway…?"** as Globex and note it is *Globex's* address | "Restricted documents never reach the model. Another company's content doesn't exist for me. The same question gets each company's own answer." | Two refusals; Globex gets `vpn.globex-corp.example` |
| 2:15–3:15 | Sign in as **emp.eng@acme.com** → Assistant: **"Please open a ticket: my VPN drops every 10 minutes since this morning."** Show the confirmation card (don't click yet), then **Confirm** | "The assistant never changes anything on its own — it proposes, I review the exact arguments, and only my click executes it, through a permission-checked MCP tool." | Card with summary + arguments → success with `ACME-0000N`; the card cannot be reused |
| 3:15–4:05 | Sign in as **it@acme.com** → *Tickets*: see the ticket with its requester; change its status to `in_progress` → Confirm. Sign in as **admin@acme.com** → *Audit log*, filter `tool.execute`, show who did it; click *Export CSV* | "IT staff see the whole queue and can change status — an employee can't. The audit log is append-only and shows who proposed and who executed." | Audit rows for `tool.propose` / `tool.execute` with user ids |
| 4:05–5:00 | Show the evaluation report (section 2 table; then E1 and E4) | "Targets versus measured values: unauthorized retrieval 100% blocked, unauthorized writes 100% blocked, Recall@5, citation correctness, tool success, latency. E1/E4 compare against weaker baselines." | Numbers **from your real run** — never from a development run |

## If something goes wrong on camera

- **LLM rate limit / error (502):** use *Tickets → Open a ticket* (the form needs no LLM) and keep the story going; mention the retry/timeout design.
- **A refusal where you expected an answer:** the relevance threshold is too high for your embedding model — see the threshold sweep in the report.
- **Stale session after a restart:** sign out and back in.

## Slide outline (10 slides)

1. Title, team, supervisor · 2. Problem (scattered knowledge, slow support, leaky AI retrieval, disconnected tools) ·
3. Solution overview (diagram from `docs/ARCHITECTURE.md`) · 4. Tenant & access model (3 levels, roles) ·
5. Access-aware RAG (filter + SQL re-check, citations, refusal) · 6. MCP gateway (4 tools, the 7 checks, confirmation) ·
7. Audit & observability · 8. Evaluation design (dataset, oracle, scenarios) · 9. Results table + experiments E1–E5 ·
10. Limitations & future work (real IdP/ITSM, multilingual, TLS/rate-limits).
