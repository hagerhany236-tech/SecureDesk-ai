from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from .enums import AccessLevel, Role


class LoginRequest(BaseModel):
    tenant: str = Field(min_length=1, max_length=50)
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=72)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class TenantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    slug: str
    name: str


class MeOut(BaseModel):
    id: int
    email: str
    full_name: str
    role: Role
    team: str | None
    tenant: TenantOut


class UserCreate(BaseModel):
    email: str = Field(min_length=3, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    full_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=8, max_length=72)
    role: Role = Role.EMPLOYEE
    team: str | None = Field(default=None, max_length=50)


class UserUpdate(BaseModel):
    role: Role | None = None
    team: str | None = Field(default=None, max_length=50)
    is_active: bool | None = None


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    email: str
    full_name: str
    role: Role
    team: str | None
    is_active: bool


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    filename: str
    file_type: str
    size_bytes: int
    access_level: AccessLevel
    team: str | None
    uploaded_by: int
    created_at: datetime


class DocumentDetail(DocumentOut):
    text_preview: str = ""
    text_length: int = 0


# ---------------- Week 2: search / chat ----------------
class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int | None = Field(default=None, ge=1, le=20)


class SearchHit(BaseModel):
    doc_id: int
    filename: str
    chunk_index: int
    score: float
    text: str


class SearchResponse(BaseModel):
    hits: list[SearchHit]


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class Citation(BaseModel):
    n: int
    doc_id: int
    filename: str
    chunk_index: int
    snippet: str
    score: float


class TraceHit(BaseModel):
    doc_id: int
    filename: str
    chunk_index: int
    score: float
    used: bool  # False = retrieved but below MIN_RELEVANCE_SCORE


class Usage(BaseModel):
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    latency_ms: int


class PendingActionOut(BaseModel):
    id: str
    tool: str
    arguments: dict
    summary: str
    expires_at: datetime
    status: str = "pending"


class ChatResponse(BaseModel):
    # type: answer | refusal | clarification | confirmation_required | tool_result | tool_error
    type: str = "answer"
    answered: bool
    answer: str  # always the human-readable message to show
    refusal_reason: str | None = None
    citations: list[Citation] = []
    retrieval_trace: list[TraceHit] = []
    usage: Usage | None = None
    pending_action: PendingActionOut | None = None
    tool_result: dict | None = None
    intent: str | None = None


class ReindexResponse(BaseModel):
    documents: int
    chunks: int


class LLMCallOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    user_id: int
    provider: str
    model: str
    status: str
    latency_ms: int
    prompt_tokens: int | None
    completion_tokens: int | None
    attempts: int
    error: str | None
    created_at: datetime


class LLMUsageTotals(BaseModel):
    calls: int
    errors: int
    prompt_tokens: int
    completion_tokens: int
    avg_latency_ms: float | None


class LLMUsageResponse(BaseModel):
    totals: LLMUsageTotals
    recent: list[LLMCallOut]


# ---------------- Week 3: actions, tickets, audit ----------------
class ActionResultOut(BaseModel):
    status: str
    tool: str
    result: dict


class TicketOut(BaseModel):
    ticket_ref: str
    title: str
    status: str
    priority: str
    created_at: datetime | None
    requester: str | None = None


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    tenant_id: int | None
    user_id: int | None
    event_type: str
    outcome: str
    tool: str | None
    resource: str | None
    details: dict
    created_at: datetime


class ProposeActionRequest(BaseModel):
    tool: str = Field(min_length=1, max_length=50)
    arguments: dict = Field(default_factory=dict)
