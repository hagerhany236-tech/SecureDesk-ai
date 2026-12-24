import threading
import uuid
from dataclasses import dataclass

from qdrant_client import QdrantClient
from qdrant_client.http import models as qm

from ..enums import AccessLevel, Role
from ..models import User


@dataclass
class ChunkRecord:
    tenant_id: int
    doc_id: int
    chunk_index: int
    filename: str
    access_level: str
    team: str | None
    text: str


@dataclass
class Hit:
    doc_id: int
    filename: str
    chunk_index: int
    text: str
    score: float


def qdrant_acl_filter(user: User) -> qm.Filter:
    """Qdrant version of app.access.document_visibility_filter — keep the two in sync.
    tests/test_acl_consistency.py proves they return the same documents for every user."""
    in_tenant = qm.FieldCondition(key="tenant_id", match=qm.MatchValue(value=user.tenant_id))
    if user.role == Role.ADMIN.value:
        return qm.Filter(must=[in_tenant])

    allowed: list = [
        qm.FieldCondition(key="access_level", match=qm.MatchValue(value=AccessLevel.TENANT.value))
    ]
    if user.team:
        allowed.append(
            qm.Filter(
                must=[
                    qm.FieldCondition(key="access_level", match=qm.MatchValue(value=AccessLevel.TEAM.value)),
                    qm.FieldCondition(key="team", match=qm.MatchValue(value=user.team)),
                ]
            )
        )
    return qm.Filter(must=[in_tenant, qm.Filter(should=allowed)])


def build_qdrant_client(url: str) -> QdrantClient:
    if url == ":memory:":
        return QdrantClient(location=":memory:")
    return QdrantClient(url=url, check_compatibility=False)


class VectorStore:
    def __init__(self, client: QdrantClient, collection: str):
        self.client = client
        self.collection = collection
        self._ready = False
        self._lock = threading.Lock()

    def ensure_collection(self, dim: int) -> None:
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            if not self.client.collection_exists(self.collection):
                self.client.create_collection(
                    self.collection,
                    vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE),
                )
                for field, schema in [
                    ("tenant_id", qm.PayloadSchemaType.INTEGER),
                    ("doc_id", qm.PayloadSchemaType.INTEGER),
                    ("access_level", qm.PayloadSchemaType.KEYWORD),
                    ("team", qm.PayloadSchemaType.KEYWORD),
                ]:
                    self.client.create_payload_index(self.collection, field_name=field, field_schema=schema)
            else:
                size = self.client.get_collection(self.collection).config.params.vectors.size
                if size != dim:
                    raise RuntimeError(
                        f"Collection '{self.collection}' has vector size {size} but the embedding model "
                        f"produces {dim}. Use a new QDRANT_COLLECTION name and call POST /admin/reindex."
                    )
            self._ready = True

    @staticmethod
    def _point_id(doc_id: int, chunk_index: int) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"securedesk/{doc_id}/{chunk_index}"))

    def upsert(self, records: list[ChunkRecord], vectors: list[list[float]], dim: int) -> None:
        self.ensure_collection(dim)
        points = [
            qm.PointStruct(
                id=self._point_id(r.doc_id, r.chunk_index),
                vector=vec,
                payload={
                    "tenant_id": r.tenant_id,
                    "doc_id": r.doc_id,
                    "chunk_index": r.chunk_index,
                    "filename": r.filename,
                    "access_level": r.access_level,
                    "team": r.team,
                    "text": r.text,
                },
            )
            for r, vec in zip(records, vectors)
        ]
        for i in range(0, len(points), 64):
            self.client.upsert(self.collection, points=points[i : i + 64])

    def search(self, vector: list[float], flt: qm.Filter, limit: int, dim: int) -> list[Hit]:
        self.ensure_collection(dim)
        res = self.client.query_points(
            self.collection, query=vector, query_filter=flt, limit=limit, with_payload=True
        )
        return [
            Hit(
                doc_id=p.payload["doc_id"],
                filename=p.payload["filename"],
                chunk_index=p.payload["chunk_index"],
                text=p.payload["text"],
                score=float(p.score),
            )
            for p in res.points
        ]

    def delete_document(self, tenant_id: int, doc_id: int, dim: int) -> None:
        self.ensure_collection(dim)
        self.client.delete(
            self.collection,
            points_selector=qm.FilterSelector(
                filter=qm.Filter(
                    must=[
                        qm.FieldCondition(key="tenant_id", match=qm.MatchValue(value=tenant_id)),
                        qm.FieldCondition(key="doc_id", match=qm.MatchValue(value=doc_id)),
                    ]
                )
            ),
        )

    def reset(self) -> None:
        """Drop the whole collection (tests / full re-index)."""
        if self.client.collection_exists(self.collection):
            self.client.delete_collection(self.collection)
        self._ready = False
