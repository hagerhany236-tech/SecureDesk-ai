import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="securedesk-test-")
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_tmp}/test.db"
os.environ["SECRET_KEY"] = "test-secret-key-that-is-at-least-32-chars-long"
os.environ["UPLOAD_DIR"] = f"{_tmp}/uploads"
os.environ["QDRANT_URL"] = ":memory:"
os.environ["EMBEDDING_PROVIDER"] = "hash"
os.environ["MIN_RELEVANCE_SCORE"] = "0.2"
for _k in ("LLM_API_KEY", "LLM_MODEL"):
    os.environ.pop(_k, None)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.agent.prompts import ROUTER_SYSTEM_PROMPT  # noqa: E402
from app.llm import LLMResult  # noqa: E402
from app.main import app  # noqa: E402
from app.rag.providers import get_llm_client, get_vector_store  # noqa: E402
from app.seed import seed  # noqa: E402

PASSWORD = "Passw0rd!demo"


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    get_vector_store().reset()
    with SessionLocal() as db:
        seed(db, PASSWORD)
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def login(client):
    def _login(tenant: str, email: str, password: str = PASSWORD) -> dict:
        r = client.post("/auth/login", json={"tenant": tenant, "email": email, "password": password})
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    return _login


@pytest.fixture
def upload(client):
    def _upload(headers, filename="vpn.txt", content=b"VPN troubleshooting steps", **form):
        return client.post(
            "/documents",
            headers=headers,
            files={"file": (filename, content, "application/octet-stream")},
            data=form,
        )

    return _upload


class FakeLLM:
    provider_name = "fake"
    model = "fake-model"

    def __init__(self):
        self.reply = "Restart the VPN client and re-enter your credentials [1]."
        self.error = None
        self.calls = []         # answer-generation calls: (system, user)
        self.router_calls = []  # routing calls: user message
        self.router_reply = '{"intent": "knowledge_question", "arguments": {}, "clarification": null}'

    def complete(self, system, user):
        if system == ROUTER_SYSTEM_PROMPT:
            self.router_calls.append(user)
            text = self.router_reply
        else:
            self.calls.append((system, user))
            text = self.reply
        if self.error:
            raise self.error
        return LLMResult(text=text, model=self.model, prompt_tokens=120, completion_tokens=20,
                         latency_ms=42, attempts=1)


@pytest.fixture
def fake_llm():
    fake = FakeLLM()
    app.dependency_overrides[get_llm_client] = lambda: fake
    return fake
