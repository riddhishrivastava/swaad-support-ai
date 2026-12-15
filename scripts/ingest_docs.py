"""Read the help docs, chunk them, embed them and store them in Chroma.

Run with: uv run python -m scripts.ingest_docs
"""

import chromadb
from sentence_transformers import SentenceTransformer

from swaad.config import PROJECT_ROOT, get_settings
from swaad.rag.chunking import Chunk, chunk_document

DOCS_DIR = PROJECT_ROOT / "data" / "help_docs"
CHROMA_DIR = PROJECT_ROOT / ".chroma"
COLLECTION_NAME = "help_docs"


def load_chunks() -> list[Chunk]:
    """Chunk every markdown file in data/help_docs/ (sorted, so the order is stable)."""
    chunks: list[Chunk] = []
    for path in sorted(DOCS_DIR.glob("*.md")):
        raw = path.read_text(encoding="utf-8")  # utf-8 because the docs contain the rupee sign
        chunks.extend(chunk_document(path.name, raw))
    return chunks


def store_chunks(chunks: list[Chunk], embeddings: list[list[float]]) -> None:
    """Replace the 'help_docs' collection with these chunks."""
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))

    # Delete and recreate, so running the script twice never creates duplicates.
    existing = [c.name for c in client.list_collections()]
    if COLLECTION_NAME in existing:
        client.delete_collection(COLLECTION_NAME)
    collection = client.create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},  # compare vectors by cosine distance
    )

    collection.add(
        ids=[c.id for c in chunks],
        documents=[c.text for c in chunks],
        embeddings=embeddings,
        metadatas=[c.metadata.model_dump() for c in chunks],
    )


def print_summary(chunks: list[Chunk]) -> None:
    """Print how many chunks each document produced, then the total."""
    counts: dict[str, int] = {}
    for chunk in chunks:
        counts[chunk.metadata.source] = counts.get(chunk.metadata.source, 0) + 1
    for source, count in counts.items():
        print(f"  {source}: {count}")
    print(f"Total: {len(chunks)} chunks from {len(counts)} documents")


def main() -> None:
    settings = get_settings()
    chunks = load_chunks()
    if not chunks:
        raise SystemExit(f"No chunks found. Is {DOCS_DIR} empty?")

    print(f"Embedding {len(chunks)} chunks with {settings.embedding_model} ...")
    model = SentenceTransformer(settings.embedding_model)  # downloads on first run
    vectors = model.encode(
        [c.text for c in chunks],
        normalize_embeddings=True,  # unit-length vectors work best with cosine distance
    )

    store_chunks(chunks, vectors.tolist())
    print(f"Stored in {CHROMA_DIR} (collection '{COLLECTION_NAME}')")
    print_summary(chunks)


if __name__ == "__main__":
    main()
