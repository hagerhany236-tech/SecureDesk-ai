import hashlib
import math
import re
from typing import Protocol


class Embedder(Protocol):
    @property
    def dim(self) -> int: ...
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class SentenceTransformerEmbedder:
    """Real semantic embeddings. The model is downloaded/loaded lazily on first use."""

    def __init__(self, model_name: str):
        self.model_name = model_name
        self._model = None

    def _get(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self.model_name)
        return self._model

    @property
    def dim(self) -> int:
        return int(self._get().get_sentence_embedding_dimension())

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._get().encode(texts, normalize_embeddings=True, batch_size=32).tolist()

    def embed_query(self, text: str) -> list[float]:
        return self._get().encode([text], normalize_embeddings=True)[0].tolist()


_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "is", "are", "was", "be", "do",
    "does", "how", "what", "my", "your", "i", "it", "me", "we", "you", "can", "with", "if", "at",
    "by", "this", "that", "as", "from", "should", "when", "where", "which", "who",
}


class HashEmbedder:
    """Tiny deterministic bag-of-words embedder (hashing trick). No downloads, no GPU.
    For tests and offline development only — retrieval quality is far below a real model."""

    def __init__(self, dim: int = 512):
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        for tok in _TOKEN.findall(text.lower()):
            if tok in _STOP or len(tok) < 2:
                continue
            if len(tok) > 3 and tok.endswith("s"):
                tok = tok[:-1]  # crude plural stemming
            h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
            vec[h % self._dim] += 1.0 if (h >> 40) & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec] if norm else vec

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


def build_embedder(provider: str, model_name: str) -> Embedder:
    if provider == "hash":
        return HashEmbedder()
    if provider == "sentence-transformers":
        return SentenceTransformerEmbedder(model_name)
    raise ValueError(f"Unknown EMBEDDING_PROVIDER '{provider}'")
