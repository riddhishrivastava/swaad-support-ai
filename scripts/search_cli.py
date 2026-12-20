"""Search the help docs from the terminal.

Run with: uv run python -m scripts.search_cli "my question" [--service food]
"""

import sys

from scripts.cli_args import USAGE_SERVICE, split_service_flag
from swaad.rag.retrieval import retrieve
from swaad.rag.search import CollectionNotFoundError, SearchResult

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
    try:
        service, query = split_service_flag(sys.argv[1:])
    except ValueError as exc:
        raise SystemExit(str(exc))
    if not query:
        raise SystemExit(
            f'Usage: uv run python -m scripts.search_cli "my question" [{USAGE_SERVICE}]'
        )

    try:
        results = retrieve(query, k=4, service=service)
    except CollectionNotFoundError:
        raise SystemExit(
            "No index found. Run this first: uv run python -m scripts.ingest_docs"
        )

    for rank, result in enumerate(results, start=1):
        print(format_result(rank, result))
        print()


if __name__ == "__main__":
    main()
