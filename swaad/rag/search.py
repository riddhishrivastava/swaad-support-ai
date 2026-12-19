"""Vector search over the help docs stored in Chroma (v1: no LLM, no reranking)."""

from functools import lru_cache
from typing import Any

import chromadb
from pydantic import BaseModel
from sentence_transformers import SentenceTransformer

from swaad.config import get_settings
from swaad.rag.chunking import ChunkMetadata
from swaad.rag.constants import (
    CHROMA_DIR,
    COLLECTION_NAME,
    GENERAL_SERVICE,
    VALID_SERVICES,
    VALID_TOPICS,
)

# SPEC does not say how to embed queries. The bge-v1.5 authors recommend this
# prefix for short questions searching longer passages. Documents get no prefix
# (ingestion used none). Set to "" to switch it off.
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class CollectionNotFoundError(Exception):
    """The Chroma folder or the 'help_docs' collection does not exist yet."""


class SearchResult(BaseModel):
    """One chunk found by a search."""

    text: str
    metadata: ChunkMetadata
    score: float  # 1 - cosine distance; higher means closer
    rerank_score: float | None = None  # cross-encoder score; only set when RERANK is on


@lru_cache  # load the embedding model once per process
def _get_model() -> SentenceTransformer:
    return SentenceTransformer(get_settings().embedding_model)


def _get_collection() -> Any:
    """Open the stored collection, or raise a clear error if ingestion hasn't run."""
    if not CHROMA_DIR.exists():
        raise CollectionNotFoundError(f"{CHROMA_DIR} does not exist.")
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    if COLLECTION_NAME not in [c.name for c in client.list_collections()]:
        raise CollectionNotFoundError(f"Collection '{COLLECTION_NAME}' not found.")
    return client.get_collection(COLLECTION_NAME)


def to_results(raw: dict[str, Any]) -> list[SearchResult]:
    """Turn Chroma's raw query answer into SearchResult objects (closest first)."""
    # Chroma returns one list per query; we only ever send one query, so take [0].
    documents = raw["documents"][0]
    metadatas = raw["metadatas"][0]
    distances = raw["distances"][0]
    return [
        SearchResult(
            text=text,
            metadata=ChunkMetadata(**metadata),
            score=1.0 - distance,
        )
        for text, metadata, distance in zip(documents, metadatas, distances)
    ]


def allowed_services(service: str) -> list[str]:
    """Services a filter keeps: the one asked for, plus the general 'all' chunks."""
    if service not in VALID_SERVICES:
        raise ValueError(f"Unknown service '{service}'. Valid: {sorted(VALID_SERVICES)}")
    return sorted({service, GENERAL_SERVICE})  # service="all" gives just ["all"]


def check_topic(topic: str) -> str:
    """Return the topic if it is a real label, else raise ValueError."""
    if topic not in VALID_TOPICS:
        raise ValueError(f"Unknown topic '{topic}'. Valid: {sorted(VALID_TOPICS)}")
    return topic


def build_where(service: str | None = None, topic: str | None = None) -> dict[str, Any] | None:
    """Chroma 'where' clause for the filter; None means no filter at all."""
    conditions: list[dict[str, Any]] = []
    if service is not None:
        conditions.append({"service": {"$in": allowed_services(service)}})
    if topic is not None:
        conditions.append({"topic": check_topic(topic)})
    if not conditions:
        return None
    return conditions[0] if len(conditions) == 1 else {"$and": conditions}  # Chroma wants $and for 2+


def search(
    query: str, k: int = 4, service: str | None = None, topic: str | None = None
) -> list[SearchResult]:
    """Return the k chunks closest in meaning to the query.

    service / topic (optional) keep only chunks with that label; for service, the
    general 'all' chunks are kept too. With neither given this is exactly v1.
    """
    where = build_where(service, topic)  # validate before the slow model load
    collection = _get_collection()
    vector = _get_model().encode(
        QUERY_PREFIX + query,
        normalize_embeddings=True,  # same as ingestion
    )
    if where is None:
        raw = collection.query(query_embeddings=[vector.tolist()], n_results=k)
    else:
        raw = collection.query(query_embeddings=[vector.tolist()], n_results=k, where=where)
    return to_results(raw)
