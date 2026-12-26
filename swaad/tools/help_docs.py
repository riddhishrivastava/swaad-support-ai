"""search_help_docs: a thin wrapper over retrieve() for the agents (SPEC section 7).

It needs no customer_id because the help docs are the same for everyone.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

from pydantic import BaseModel

from swaad.tools.common import ToolError

if TYPE_CHECKING:  # only a type hint: importing swaad.rag.* loads torch and chromadb (about 15 s)
    from swaad.rag.search import SearchResult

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
    retrieve_fn: Callable[..., list["SearchResult"]] | None = None,  # tests pass a fake
) -> HelpDocsResult | ToolError:
    """Top 4 help-doc excerpts for the question, optionally for one service / topic."""
    if not query.strip():
        return ToolError(error="Please give a question to search the help docs for.")
    if retrieve_fn is None:
        # Loaded on the first real search, not when this file is imported (the MCP server starts fast).
        from swaad.rag.retrieval import retrieve

        retrieve_fn = retrieve
    try:
        results = retrieve_fn(query, k=TOP_K, service=service, topic=topic)
    except ValueError as exc:  # unknown service or topic; the message lists the valid ones
        return ToolError(error=str(exc))
    except Exception as exc:
        from swaad.rag.search import CollectionNotFoundError  # imported here: only an error needs it

        if not isinstance(exc, CollectionNotFoundError):
            raise  # anything else is not ours to hide (ToolContext.run turns it into the generic sentence)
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
