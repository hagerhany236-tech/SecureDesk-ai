# SecureDesk AI — Architecture

## 1. What it is

A multi-tenant IT assistant. Employees ask questions and get answers **only from documents they are allowed to read**,
with citations. They can also ask the assistant to perform a few IT actions (open a ticket, check a ticket, search their
assets; IT staff can change a ticket's status). Every state-changing action needs an explicit confirmation, and everything
that matters is written to an append-only audit log.

## 2. Components

```mermaid
flowchart LR
    U[Employee / IT / Admin] --> UI[Streamlit UI :8501]
    UI -->|HTTPS + JWT| API[FastAPI :8000]
    API --> AUTH[Auth, tenant context, RBAC]
    API --> AG[LangGraph agent]
    AG -->|router prompt| LLM[(Hosted LLM API)]
    AG --> RAG[Access-aware RAG]
    RAG --> Q[(Qdrant: vectors + ACL payload)]
    RAG --> LLM
    AG -->|propose only| PA[(pending_actions)]
    UI -->|confirm| API
    API -->|MCP call + signed context| GW[MCP gateway / server]
    GW --> TOOLS[4 tools]
    TOOLS --> PG[(PostgreSQL)]
    GW --> AUD[(audit_events, append-only)]
    AUTH --> PG
    RAG --> PG
```

| Part | Where | Responsibility |
|---|---|---|
| API, auth | `app/main.py`, `app/deps.py`, `app/security.py`, `app/routers/` | JWT login, tenant & role resolved from the **database row**, REST endpoints |
| Visibility rule | `app/access.py` (SQL) · `app/rag/vectorstore.py::qdrant_acl_filter` (Qdrant) | one policy, two implementations, proven identical by `tests/test_acl_consistency.py` |
| RAG | `app/rag/` | chunking, embeddings, indexing, ACL-filtered retrieval, grounded prompt, citation check, refusal |
| LLM client | `app/llm.py` | OpenAI-compatible or Anthropic; timeouts, bounded retries, key never logged/returned |
| Agent | `app/agent/` | LangGraph: classify → knowledge / clarify / propose write / run read |
| MCP gateway | `app/mcp_gateway/` | MCP server + client, strict schemas, role scopes, confirmation, audit |
| UI | `ui/` | Streamlit; displays what the API allows, never decides permissions |
| Evaluation | `eval/` | dataset, independent oracle, metrics, experiments E1–E5 |

## 3. Data model (PostgreSQL)

`tenants` · `users` (tenant_id, role, team, is_active) · `documents` (tenant_id, access_level, team, text) ·
`tickets` · `assets` · `pending_actions` (single-use confirmations) · `audit_events` (append-only) · `llm_calls` (usage/latency/errors).
Qdrant holds one collection; every vector carries `tenant_id`, `doc_id`, `access_level`, `team` as payload.

## 4. Flows

### 4.1 Upload (admin / IT staff)
`POST /documents` → extract text (PDF/DOCX/TXT) → chunk → embed → write to Qdrant **before** committing to PostgreSQL.
If indexing fails nothing is saved (503). Delete removes the vectors first.

### 4.2 Question
```
POST /chat → LangGraph.classify (LLM → JSON, validated by Pydantic; malformed ⇒ safe default = knowledge question)
          → retrieve: Qdrant search with the ACL filter  →  SQL re-check of every hit
          → nothing relevant (score < MIN_RELEVANCE_SCORE)?  refuse WITHOUT calling the LLM
          → LLM answers from numbered sources, must cite [n]
          → no valid citation / "INSUFFICIENT_CONTEXT"?  refuse
```

### 4.3 State-changing action
```mermaid
sequenceDiagram
    participant U as User (UI)
    participant A as API / LangGraph
    participant D as DB (pending_actions)
    participant G as MCP gateway
    U->>A: "Please open a ticket: …"
    A->>G: propose (validate args, role, precheck)
    G->>D: store proposal (hash of exact arguments, 10 min TTL)
    A-->>U: confirmation card (summary + exact arguments)
    U->>A: POST /actions/{id}/confirm
    A->>G: MCP call_tool — signed 60 s context in _meta, confirmation id in _meta
    G->>G: identity → tool → role → arguments → confirmation (user, tool, hash, unused, unexpired)
    G->>D: atomically claim confirmation; run tool; write audit event (one transaction)
    G-->>U: ticket reference
```
Chatting can never execute a write: confirmation is a separate authenticated request, and its arguments come from the
stored proposal, not from the request.

## 5. Security model

| Threat | Control |
|---|---|
| Reading another company's data | tenant is taken from the DB user row; every query/filter is tenant-scoped; foreign ids return 404 |
| Reading restricted documents inside a company | `tenant` / `team` / `admin` access levels enforced in Qdrant filter **and** re-checked in SQL; restricted text never reaches the LLM prompt |
| Model / prompt-injection forging identity or arguments | identity is a signed 60 s token in MCP `_meta` (never a tool argument, its own audience); tool schemas contain no tenant/user fields and forbid extra fields |
| Model triggering a write | writes only create a *proposal*; execution needs the user's separate confirmation |
| Replay / tampering of confirmations | single-use (atomic claim), bound to user + tool + SHA-256 of the exact arguments, 10 min TTL |
| Privilege escalation inside a company | tool-level role scopes (`update_ticket_status` = IT staff/admin only) + row-level scoping (employees see only their tickets/assets); role re-read from the DB on every request |
| Tampering with the audit trail | database triggers reject UPDATE/DELETE on `audit_events` (PostgreSQL and SQLite) |
| Spreadsheet formula injection in CSV export | cells starting with `= + - @` are neutralised |
| Secrets | LLM key, JWT secret and DB password live only in `.env` / server environment; errors never include provider response bodies |

## 6. API

| Endpoint | Who | Purpose |
|---|---|---|
| `POST /auth/login`, `GET /auth/me` | all | login (tenant + email + password), current user |
| `POST /chat` | all | routed answer / clarification / confirmation request / tool result |
| `POST /search` | all | retrieval only (debugging, Recall@5) |
| `POST /actions`, `GET /actions/{id}`, `POST /actions/{id}/confirm`, `POST /actions/{id}/cancel` | all (own actions) | propose, inspect, confirm, cancel a write |
| `GET /tickets` | all | own tickets (employee) / whole tenant (IT, admin) |
| `GET /documents`, `GET /documents/{id}` | all | documents the caller may read |
| `POST /documents` | IT staff, admin | upload (IT: tenant or own team) |
| `DELETE /documents/{id}` | admin | delete (vectors first) |
| `GET/POST /admin/users`, `PATCH /admin/users/{id}` | admin | users and roles |
| `GET /admin/audit`, `GET /admin/audit/export` | admin | audit trail, CSV export |
| `GET /admin/llm-usage`, `POST /admin/reindex` | admin | LLM usage/latency/errors; rebuild the index |

## 7. MCP tools

| Tool | Type | Roles | Scope |
|---|---|---|---|
| `create_ticket` | write + confirm | employee, IT, admin | ticket belongs to the caller |
| `check_ticket_status` | read | all | employee: own · IT/admin: tenant |
| `search_assets` | read | all | employee: assigned to them · IT/admin: tenant |
| `update_ticket_status` | write + confirm | IT, admin | tenant; checked at proposal time too |

The same server runs standalone over stdio: `python -m app.mcp_gateway.server`.

## 8. Configuration (`.env`)

`SECRET_KEY`, `DATABASE_URL`, `POSTGRES_*`, `QDRANT_URL`, `EMBEDDING_PROVIDER` / `EMBEDDING_MODEL`, `CHUNK_STRATEGY` / `CHUNK_SIZE` /
`CHUNK_OVERLAP`, `RETRIEVAL_TOP_K`, `MIN_RELEVANCE_SCORE`, `LLM_PROVIDER` / `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` /
`LLM_TIMEOUT_S` / `LLM_MAX_RETRIES` / `LLM_MAX_TOKENS`, `UPLOAD_DIR`, `MAX_UPLOAD_MB`, `SEED_PASSWORD`. See `.env.example`.

## 9. Known limitations (be upfront about these in the report)

- **Demo scope:** two seeded companies, mock ticket/asset data, no real identity provider or ITSM; English only; scanned PDFs are not supported.
- **Prompt injection:** document text is treated as untrusted and cannot trigger actions, but a malicious document could still bend the *wording* of an answer; citations let the reader check.
- **No login rate-limiting or lockout**, no password-reset flow, no TLS termination — put the stack behind a TLS reverse proxy before any real use.
- **MCP transport:** client and server run in the same process; the context token travels in request metadata. If the server were exposed on a network it would additionally need transport authentication.
- **Audit immutability** is enforced by triggers; a database superuser can still remove them.
- **Two LLM calls per chat message** (routing + answer) — latency and quota cost.
- Tables are created with `create_all` (no migrations); `qdrant/qdrant:latest` is not pinned.
