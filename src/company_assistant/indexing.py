"""Semantic index: local embeddings + Qdrant local mode + a manifest for updates.

Lifecycle (see deliverables/DECISIONS.md, Phase 5):
- Each record gets a *revision* fingerprint (hash of its text, roles, status).
- Chunk IDs are derived from source_id + revision + chunk number, so they are
  stable while a record is unchanged and new when it changes.
- sync() compares current records with manifest.json: new or changed records
  are upserted, records that disappeared are deleted, unchanged ones are kept.
- If incremental sync fails, or the model/chunking changed, rebuild() runs.
- Permissions: every chunk stores allowed_roles; searches filter on the role
  inside Qdrant, and results are re-checked against the current permitted
  records before they are returned (stale or malformed chunks are dropped).
"""

import hashlib
import json
import time
import uuid
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from qdrant_client import QdrantClient, models

from company_assistant.models import CompanyDocument, EmployeeContext, SearchResult
from company_assistant.security import filter_permitted

EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
EMBEDDING_SIZE = 384
# bge models expect this prefix on queries (not on stored passages).
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
COLLECTION = "company_knowledge"
DEFAULT_INDEX_DIR = Path("data/index")
Chunking = Literal["record", "fixed"]
FIXED_CHUNK_SIZE = 200
FIXED_CHUNK_OVERLAP = 50
CHUNK_NAMESPACE = uuid.UUID("6f1c2a52-7d1e-4f38-9a53-1c0e7b9d4a10")


class SourceEntry(BaseModel):
    revision: str
    chunk_ids: list[str]


class Manifest(BaseModel):
    embedding_model: str
    chunking: Chunking
    last_indexed_at: datetime | None = None
    sources: dict[str, SourceEntry] = Field(default_factory=dict)


class SyncReport(BaseModel):
    """Visible result of one index synchronization."""

    mode: Literal["incremental", "rebuild"]
    added: list[str] = Field(default_factory=list)
    updated: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    unchanged: int = 0
    chunk_count: int = 0
    last_indexed_at: datetime
    seconds: float = 0.0

    def summary(self) -> str:
        return (
            f"Index {self.mode}: +{len(self.added)} new, {len(self.updated)} updated, "
            f"-{len(self.removed)} removed, {self.unchanged} unchanged "
            f"({self.chunk_count} chunks, last indexed "
            f"{self.last_indexed_at:%Y-%m-%d %H:%M:%S} UTC)"
        )


# ---------- chunking and identifiers ----------


def chunk_text(text: str, chunking: Chunking) -> list[str]:
    """Whole record, or fixed-size character windows that end on a space."""

    text = " ".join(text.split())
    if chunking == "record" or len(text) <= FIXED_CHUNK_SIZE:
        return [text]
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + FIXED_CHUNK_SIZE, len(text))
        if end < len(text):
            space = text.rfind(" ", start + FIXED_CHUNK_SIZE // 2, end)
            end = space if space > start else end
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - FIXED_CHUNK_OVERLAP, start + 1)
    return chunks


def record_text(document: CompanyDocument) -> str:
    return f"{document.title}\n{document.content}"


def revision_of(document: CompanyDocument) -> str:
    """Fingerprint of everything that should trigger re-indexing."""

    material = json.dumps(
        {
            "text": record_text(document),
            "roles": sorted(document.allowed_roles),
            "confidentiality": document.confidentiality,
            "metadata": document.metadata,
            "occurred_at": document.occurred_at.isoformat()
            if document.occurred_at
            else None,
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def chunk_id(source_id: str, revision: str, index: int) -> str:
    return str(uuid.uuid5(CHUNK_NAMESPACE, f"{source_id}|{revision}|{index}"))


# ---------- embeddings ----------


@lru_cache(maxsize=1)
def _model():
    from sentence_transformers import SentenceTransformer

    try:  # use the cached copy without contacting the Hub (works offline)
        return SentenceTransformer(EMBEDDING_MODEL, local_files_only=True)
    except OSError:  # first run on a new machine: download once
        return SentenceTransformer(EMBEDDING_MODEL)


def embed_passages(texts: list[str]) -> list[list[float]]:
    return _model().encode(texts, normalize_embeddings=True).tolist()


def embed_query(text: str) -> list[float]:
    return _model().encode(QUERY_PREFIX + text, normalize_embeddings=True).tolist()


# ---------- storage ----------


def _manifest_path(index_dir: Path) -> Path:
    return index_dir / "manifest.json"


def load_manifest(index_dir: Path = DEFAULT_INDEX_DIR) -> Manifest | None:
    path = _manifest_path(index_dir)
    if not path.exists():
        return None
    try:
        return Manifest.model_validate_json(path.read_text("utf-8"))
    except ValueError:
        return None  # corrupt manifest -> caller rebuilds


def _save_manifest(manifest: Manifest, index_dir: Path) -> None:
    index_dir.mkdir(parents=True, exist_ok=True)
    _manifest_path(index_dir).write_text(manifest.model_dump_json(indent=2), "utf-8")


class _Client:
    """Open Qdrant local mode briefly, so Streamlit and FastAPI don't block each other."""

    def __init__(self, index_dir: Path):
        self.path = index_dir / "qdrant"

    def __enter__(self) -> QdrantClient:
        self.path.mkdir(parents=True, exist_ok=True)
        self.client = QdrantClient(path=str(self.path))
        return self.client

    def __exit__(self, *exc) -> None:
        self.client.close()


def _points(document: CompanyDocument, revision: str, chunking: Chunking):
    chunks = chunk_text(record_text(document), chunking)
    vectors = embed_passages(chunks)
    points = []
    for index, (text, vector) in enumerate(zip(chunks, vectors, strict=True)):
        points.append(
            models.PointStruct(
                id=chunk_id(document.source_id, revision, index),
                vector=vector,
                payload={
                    "source_id": document.source_id,
                    "revision": revision,
                    "chunk_index": index,
                    "text": text,
                    "title": document.title,
                    "source_type": document.source_type,
                    "source_path": document.source_path,
                    "allowed_roles": sorted(document.allowed_roles),
                    "confidentiality": document.confidentiality,
                    "occurred_at": document.occurred_at.isoformat()
                    if document.occurred_at
                    else None,
                    "url": document.metadata.get("url"),
                    "status": document.metadata.get("status"),
                },
            )
        )
    return points


def rebuild(
    documents: list[CompanyDocument],
    index_dir: Path = DEFAULT_INDEX_DIR,
    chunking: Chunking = "record",
) -> SyncReport:
    """Delete everything and index all current records from zero."""

    started = time.perf_counter()
    manifest = Manifest(embedding_model=EMBEDDING_MODEL, chunking=chunking)
    with _Client(index_dir) as client:
        if client.collection_exists(COLLECTION):
            client.delete_collection(COLLECTION)
        client.create_collection(
            COLLECTION,
            vectors_config=models.VectorParams(
                size=EMBEDDING_SIZE, distance=models.Distance.COSINE
            ),
        )
        for document in documents:
            revision = revision_of(document)
            points = _points(document, revision, chunking)
            client.upsert(COLLECTION, points=points)
            manifest.sources[document.source_id] = SourceEntry(
                revision=revision, chunk_ids=[str(p.id) for p in points]
            )
    manifest.last_indexed_at = datetime.now(UTC)
    _save_manifest(manifest, index_dir)
    return SyncReport(
        mode="rebuild",
        added=sorted(manifest.sources),
        chunk_count=sum(len(e.chunk_ids) for e in manifest.sources.values()),
        last_indexed_at=manifest.last_indexed_at,
        seconds=round(time.perf_counter() - started, 3),
    )


def sync(
    documents: list[CompanyDocument],
    index_dir: Path = DEFAULT_INDEX_DIR,
    chunking: Chunking = "record",
) -> SyncReport:
    """Upsert new/changed records and delete removed ones; rebuild if needed."""

    manifest = load_manifest(index_dir)
    if (
        manifest is None
        or manifest.embedding_model != EMBEDDING_MODEL
        or manifest.chunking != chunking
        or not (index_dir / "qdrant").exists()
    ):
        return rebuild(documents, index_dir, chunking)

    started = time.perf_counter()
    current = {document.source_id: document for document in documents}
    report = SyncReport(mode="incremental", last_indexed_at=datetime.now(UTC))
    try:
        with _Client(index_dir) as client:
            if not client.collection_exists(COLLECTION):
                raise RuntimeError("collection missing")
            for source_id in sorted(set(manifest.sources) - set(current)):
                client.delete(
                    COLLECTION,
                    points_selector=models.PointIdsList(
                        points=manifest.sources[source_id].chunk_ids
                    ),
                )
                del manifest.sources[source_id]
                report.removed.append(source_id)
            for source_id, document in current.items():
                revision = revision_of(document)
                old = manifest.sources.get(source_id)
                if old and old.revision == revision:
                    report.unchanged += 1
                    continue
                points = _points(document, revision, chunking)
                if old:  # remove the previous revision's chunks first
                    client.delete(
                        COLLECTION,
                        points_selector=models.PointIdsList(points=old.chunk_ids),
                    )
                client.upsert(COLLECTION, points=points)
                manifest.sources[source_id] = SourceEntry(
                    revision=revision, chunk_ids=[str(p.id) for p in points]
                )
                (report.updated if old else report.added).append(source_id)
    except Exception:  # noqa: BLE001 - any failure falls back to a full rebuild
        return rebuild(documents, index_dir, chunking)

    if report.added or report.updated or report.removed:
        manifest.last_indexed_at = report.last_indexed_at
        _save_manifest(manifest, index_dir)
    report.last_indexed_at = manifest.last_indexed_at or report.last_indexed_at
    report.chunk_count = sum(len(e.chunk_ids) for e in manifest.sources.values())
    report.seconds = round(time.perf_counter() - started, 3)
    return report


# ---------- search ----------


def semantic_search(
    query: str,
    documents: list[CompanyDocument],
    employee: EmployeeContext,
    limit: int = 4,
    index_dir: Path = DEFAULT_INDEX_DIR,
) -> list[SearchResult]:
    """Role-filtered vector search; one result per source (its best chunk)."""

    if not query.strip():
        return []
    permitted = {d.source_id: d for d in filter_permitted(documents, employee)}
    role_filter = models.Filter(
        must=[
            models.FieldCondition(
                key="allowed_roles", match=models.MatchAny(any=[employee.role])
            )
        ]
    )
    with _Client(index_dir) as client:
        hits = client.query_points(
            COLLECTION,
            query=embed_query(query),
            query_filter=role_filter,
            limit=limit * 4,  # several chunks may belong to the same source
            with_payload=True,
        ).points

    results: list[SearchResult] = []
    seen: set[str] = set()
    for hit in hits:
        source_id = (hit.payload or {}).get("source_id")
        # Second permission check: the chunk must still resolve to a record the
        # employee may see *now*, with the same revision (no stale chunks).
        document = permitted.get(source_id)
        if document is None or source_id in seen:
            continue
        if hit.payload.get("revision") != revision_of(document):
            continue
        seen.add(source_id)
        results.append(SearchResult(document=document, score=float(hit.score)))
        if len(results) == limit:
            break
    return results
