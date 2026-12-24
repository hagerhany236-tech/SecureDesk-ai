import os
from dataclasses import dataclass, field
from functools import lru_cache


@dataclass(frozen=True)
class Settings:
    database_url: str
    secret_key: str
    jwt_algorithm: str
    access_token_minutes: int
    upload_dir: str
    max_upload_bytes: int
    seed_password: str
    # RAG
    qdrant_url: str
    qdrant_collection: str
    embedding_provider: str
    embedding_model: str
    chunk_strategy: str
    chunk_size: int
    chunk_overlap: int
    retrieval_top_k: int
    min_relevance_score: float
    # Hosted LLM (the key is hidden from repr so it can never leak into logs)
    llm_provider: str
    llm_base_url: str
    llm_model: str
    llm_timeout_s: float
    llm_max_retries: int
    llm_max_tokens: int
    llm_api_key: str = field(repr=False)


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


@lru_cache
def get_settings() -> Settings:
    secret = os.environ.get("SECRET_KEY", "")
    if len(secret) < 32:
        raise RuntimeError("SECRET_KEY must be set and at least 32 characters long")
    return Settings(
        database_url=os.environ["DATABASE_URL"],
        secret_key=secret,
        jwt_algorithm="HS256",
        access_token_minutes=int(_env("ACCESS_TOKEN_MINUTES", "60")),
        upload_dir=_env("UPLOAD_DIR", "./uploads"),
        max_upload_bytes=int(_env("MAX_UPLOAD_MB", "10")) * 1024 * 1024,
        seed_password=_env("SEED_PASSWORD", "Passw0rd!demo"),
        qdrant_url=_env("QDRANT_URL", "http://qdrant:6333"),
        qdrant_collection=_env("QDRANT_COLLECTION", "securedesk_chunks"),
        embedding_provider=_env("EMBEDDING_PROVIDER", "sentence-transformers"),
        embedding_model=_env("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"),
        chunk_strategy=_env("CHUNK_STRATEGY", "recursive"),
        chunk_size=int(_env("CHUNK_SIZE", "800")),
        chunk_overlap=int(_env("CHUNK_OVERLAP", "100")),
        retrieval_top_k=int(_env("RETRIEVAL_TOP_K", "5")),
        min_relevance_score=float(_env("MIN_RELEVANCE_SCORE", "0.25")),
        llm_provider=_env("LLM_PROVIDER", "openai_compatible"),
        llm_base_url=_env("LLM_BASE_URL", "https://api.openai.com/v1"),
        llm_model=_env("LLM_MODEL", ""),
        llm_timeout_s=float(_env("LLM_TIMEOUT_S", "30")),
        llm_max_retries=int(_env("LLM_MAX_RETRIES", "2")),
        llm_max_tokens=int(_env("LLM_MAX_TOKENS", "700")),
        llm_api_key=_env("LLM_API_KEY", ""),
    )
