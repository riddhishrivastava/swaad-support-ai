"""search_help_docs: a thin wrapper over retrieve() for the agents (SPEC section 7).

It needs no customer_id because the help docs are the same for everyone.
"""

from collections.abc import Callable

from pydantic import BaseModel

from swaad.rag.retrieval import retrieve
from swaad.rag.search import CollectionNotFoundError, SearchResult
from swaad.tools.common import ToolError

TOP_K = 4  # fixed; the LLM cannot change it


class HelpChunk(BaseModel):
    """One help-doc excerpt. No score: it means different things in different search modes."""

    title: str
    source: str  # filename, e.g. refunds-late-delivery.md
    heading: str
    text: str


class HelpDocsResult(BaseModel):
    chunks: list[HelpChunk]  # empty list = nothing found


def search_help_docs(
    query: str,
    service: str | None = None,
    topic: str | None = None,
    retrieve_fn: Callable[..., list[SearchResult]] = retrieve,  # tests pass a fake
) -> HelpDocsResult | ToolError:
    """Top 4 help-doc excerpts for the question, optionally for one service / topic."""
    if not query.strip():
        return ToolError(error="Please give a question to search the help docs for.")
    try:
        results = retrieve_fn(query, k=TOP_K, service=service, topic=topic)
    except ValueError as exc:  # unknown service or topic; the message lists the valid ones
        return ToolError(error=str(exc))
    except CollectionNotFoundError:
        return ToolError(error="The help docs are not available right now.")
    return HelpDocsResult(
        chunks=[
            HelpChunk(
                title=r.metadata.title,
                source=r.metadata.source,
                heading=r.metadata.heading,
                text=r.text,
            )
            for r in results
        ]
    )
