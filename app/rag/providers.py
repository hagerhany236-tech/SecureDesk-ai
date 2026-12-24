"""FastAPI dependencies for the shared embedder / vector store / LLM client.
Tests replace these with fakes via app.dependency_overrides."""
from functools import lru_cache

from ..config import get_settings
from ..llm import LLMClient, build_llm_client
from .embeddings import Embedder, build_embedder
from .vectorstore import VectorStore, build_qdrant_client


@lru_cache
def _embedder() -> Embedder:
    s = get_settings()
    return build_embedder(s.embedding_provider, s.embedding_model)


@lru_cache
def _store() -> VectorStore:
    s = get_settings()
    return VectorStore(build_qdrant_client(s.qdrant_url), s.qdrant_collection)


@lru_cache
def _llm() -> LLMClient | None:
    return build_llm_client(get_settings())


def get_embedder() -> Embedder:
    return _embedder()


def get_vector_store() -> VectorStore:
    return _store()


def get_llm_client() -> LLMClient | None:
    return _llm()


@lru_cache
def _tool_client():
    from ..mcp_gateway.client import MCPToolClient

    return MCPToolClient()


def get_tool_client():
    return _tool_client()
