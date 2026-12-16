"""Search the help docs from the terminal.

Run with: uv run python -m scripts.search_cli "my question"
"""

import sys

from swaad.rag.search import CollectionNotFoundError, SearchResult, search

PREVIEW_CHARS = 200


def format_result(rank: int, result: SearchResult) -> str:
    """Format one result as a few readable lines."""
    text = " ".join(result.text.split())  # collapse newlines into single spaces
    if len(text) > PREVIEW_CHARS:
        text = text[:PREVIEW_CHARS] + "..."
    meta = result.metadata
    return (
        f"{rank}. score {result.score:.3f}  {meta.source}  >  {meta.heading}\n"
        f"   {text}"
    )


def main() -> None:
    query = " ".join(sys.argv[1:]).strip()
    if not query:
        raise SystemExit('Usage: uv run python -m scripts.search_cli "my question"')

    try:
        results = search(query, k=4)
    except CollectionNotFoundError:
        raise SystemExit(
            "No index found. Run this first: uv run python -m scripts.ingest_docs"
        )

    for rank, result in enumerate(results, start=1):
        print(format_result(rank, result))
        print()


if __name__ == "__main__":
    main()
