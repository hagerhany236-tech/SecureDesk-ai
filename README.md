# SecureDesk AI

A secure, multi-tenant IT assistant: employees get **cited answers from the documents they're allowed to read**, and can
request IT actions (open/check tickets, search their assets; IT staff can change ticket status) through a **permission-checked MCP
gateway** with explicit confirmation and an append-only audit log.

FastAPI · PostgreSQL · Qdrant · LangGraph · MCP Python SDK · Streamlit · hosted LLM (OpenAI-compatible or Anthropic) · Docker Compose.

## Quick start

```bash
cp .env.example .env        # then edit .env — see below
docker compose up --build
```

| What | Where |
|---|---|
| UI | http://localhost:8501 |
| API docs | http://localhost:8000/docs |

In `.env` set at least: `SECRET_KEY` (32+ random chars), the database password (the same value in `POSTGRES_PASSWORD` **and** inside
`DATABASE_URL`) and the LLM: `LLM_PROVIDER`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` (Groq: `https://api.groq.com/openai/v1`).
Without an LLM key the app runs but `/chat` returns 503.

Load the demo knowledge base (66 synthetic documents for the two demo companies):
```bash
docker compose exec api python -m eval.load_demo --base-url http://localhost:8000
```

**Demo accounts** — password `Passw0rd!demo`, companies `acme` and `globex`:
`admin@…` (admin) · `it@…` (IT staff) · `emp.eng@…`, `emp.sales@…` (employees), e.g. `emp.eng@acme.com`.

## Documentation

| | |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | components, data model, flows, security model, API, MCP tools, limitations |
| [docs/EVALUATION.md](docs/EVALUATION.md) | how to run the evaluation, what each metric means, experiments E1–E5 |
| [docs/DEMO.md](docs/DEMO.md) | the 5-minute demo script and slide outline |

## Repository map

```
app/            API, auth, RAG, LLM client, LangGraph agent, MCP gateway
ui/             Streamlit UI (own Dockerfile)
eval/           evaluation dataset, oracle, metrics, experiments, demo-data loader
tests/          unit, security, agent and end-to-end tests
docs/           architecture, evaluation guide, demo script
docker-compose.yml · Dockerfile · .env.example
```

## Tests

```bash
python -m pip install -r requirements.txt -r ui/requirements.txt
python -m pytest -q                                   # SQLite, no downloads, no real LLM
TEST_DATABASE_URL=postgresql+psycopg://user:pw@host/db python -m pytest -q    # against PostgreSQL
```
The suite covers the gateway's attack paths (forged identity, replay, tampering, cross-tenant, role abuse), the SQL/Qdrant access-rule
consistency, the agent flows, the UI (driven headlessly against a real server) and the evaluation harness itself.
`tests/e2e` is skipped automatically if Streamlit isn't installed.

## Evaluation

```bash
docker compose run --rm -v "$(pwd)/eval/results:/srv/eval/results" api python -m eval.run --llm-delay 2
```
Produces `eval/results/<timestamp>/report.md` with the measured values, environment and dataset version. **Numbers in
`eval/example_report_DEV_RUN.md` come from a development run (toy embedder, mock LLM) and are not results.**

## Known limitations

See [docs/ARCHITECTURE.md §9](docs/ARCHITECTURE.md). In short: demo data only, English only, no login rate-limiting or TLS (use a reverse
proxy), two LLM calls per chat message, and the vector index image is not version-pinned.
