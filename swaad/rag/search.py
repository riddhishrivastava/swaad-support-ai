"""Vector search over the help docs stored in Chroma (v1: no LLM, no reranking)."""

from functools import lru_cache
from typing import Any

import chromadb
from pydantic import BaseModel
from sentence_transformers import SentenceTransformer

from swaad.config import get_settings
from swaad.rag.chunking import ChunkMetadata
from swaad.rag.constants import CHROMA_DIR, COLLECTION_NAME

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


def search(query: str, k: int = 4) -> list[SearchResult]:
    """Return the k chunks closest in meaning to the query."""
    collection = _get_collection()
    vector = _get_model().encode(
        QUERY_PREFIX + query,
        normalize_embeddings=True,  # same as ingestion
    )
    raw = collection.query(query_embeddings=[vector.tolist()], n_results=k)
    return to_results(raw)
