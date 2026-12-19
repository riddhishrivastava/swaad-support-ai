"""Check how well search finds the right help doc (retrieval only, no LLM).

Run with: uv run python -m scripts.eval_rag                   (uses the .env settings)
          uv run python -m scripts.eval_rag --rerank          (forces reranking on)
          uv run python -m scripts.eval_rag --hybrid          (forces hybrid search on)
          uv run python -m scripts.eval_rag --hybrid --rerank (both on)
          uv run python -m scripts.eval_rag --filter          (forces the metadata filter on)
Questions live in evals/rag_questions.jsonl (one JSON object per line). A question may
have a "service" value; it is only used when the filter is on.
"""

import json
import sys
from pathlib import Path

from pydantic import BaseModel

from swaad.config import get_settings
from swaad.rag.retrieval import retrieve
from swaad.rag.search import CollectionNotFoundError

QUESTIONS_FILE = Path(__file__).resolve().parent.parent / "evals" / "rag_questions.jsonl"
TOP_K = 4


class EvalQuestion(BaseModel):
    """One line of the questions file."""

    id: str
    question: str
    expected_sources: list[str]  # a hit means ANY of these files is found
    service: str | None = None  # set only if the question itself names the service
    note: str = ""


class EvalSummary(BaseModel):
    """Overall scores for a run."""

    total: int
    hits: int  # expected file found within the top k
    rank1: int  # expected file was the very first chunk
    hit_rate: float
    rank1_rate: float
    mrr: float  # mean reciprocal rank; a MISS counts as 0


def load_questions(path: Path = QUESTIONS_FILE) -> list[EvalQuestion]:
    """Read the JSONL file. Blank lines are skipped; a bad line gives a clear error."""
    questions: list[EvalQuestion] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            questions.append(EvalQuestion(**json.loads(line)))
        except ValueError as error:  # bad JSON and bad fields are both ValueErrors
            raise ValueError(f"{path.name} line {line_number}: {error}") from error
    return questions


def first_hit_rank(expected_sources: list[str], found_sources: list[str]) -> int | None:
    """1-based position of the first chunk whose source is expected; None if no chunk is."""
    for rank, source in enumerate(found_sources, start=1):
        if source in expected_sources:
            return rank
    return None


def is_hit(rank: int | None, k: int = TOP_K) -> bool:
    """True if the expected file was found within the top k chunks."""
    return rank is not None and rank <= k


def summarize(ranks: list[int | None], k: int = TOP_K) -> EvalSummary:
    """Turn one rank per question (None = MISS) into the overall scores."""
    total = len(ranks)
    hits = sum(1 for rank in ranks if is_hit(rank, k))
    rank1 = sum(1 for rank in ranks if rank == 1)
    reciprocal = [1 / rank if is_hit(rank, k) else 0.0 for rank in ranks]
    return EvalSummary(
        total=total,
        hits=hits,
        rank1=rank1,
        hit_rate=hits / total if total else 0.0,  # avoid dividing by zero
        rank1_rate=rank1 / total if total else 0.0,
        mrr=sum(reciprocal) / total if total else 0.0,
    )


def format_rank(rank: int | None, k: int = TOP_K) -> str:
    """'3' for a hit, 'MISS' otherwise."""
    return str(rank) if is_hit(rank, k) else "MISS"


def mode_name(hybrid: bool, rerank: bool, metadata_filter: bool = False) -> str:
    """Readable name of the search mode, for the first line of the output."""
    first = "hybrid (BM25 + vector)" if hybrid else "vector only (v1)"
    name = first + (" + rerank" if rerank else "")
    return name + (" + service filter" if metadata_filter else "")


def question_service(item: EvalQuestion, metadata_filter: bool) -> str | None:
    """The service to filter this question by; None when the filter is off or unset."""
    return item.service if metadata_filter else None


def main() -> None:
    # --hybrid / --rerank / --filter force a switch on, without editing .env
    args = sys.argv[1:]
    hybrid = True if "--hybrid" in args else None  # None = use the setting
    rerank = True if "--rerank" in args else None
    metadata_filter = True if "--filter" in args else None
    settings = get_settings()
    use_hybrid = settings.hybrid_search if hybrid is None else hybrid
    use_rerank = settings.rerank if rerank is None else rerank
    use_filter = settings.metadata_filter if metadata_filter is None else metadata_filter
    questions = load_questions()
    print(f"Mode: {mode_name(use_hybrid, use_rerank, use_filter)}")
    if use_filter:
        filtered = sum(1 for q in questions if q.service)
        print(f"Filtered questions: {filtered} of {len(questions)} (the rest run unfiltered)")
    print()
    ranks: list[int | None] = []
    try:
        for item in questions:
            service = question_service(item, use_filter)
            results = retrieve(
                item.question,
                k=TOP_K,
                hybrid=hybrid,
                rerank=rerank,
                service=service,
                metadata_filter=use_filter,
            )
            found = [result.metadata.source for result in results]
            rank = first_hit_rank(item.expected_sources, found)
            ranks.append(rank)
            expected = ", ".join(item.expected_sources)
            tag = f"  [service={service}]" if service else ""
            print(f"{item.id}  rank: {format_rank(rank):<4}  expected: {expected}{tag}")
            print(f"       {item.question}")
    except CollectionNotFoundError:
        raise SystemExit(
            "No index found. Run this first: uv run python -m scripts.ingest_docs"
        )

    summary = summarize(ranks)
    print()
    print(f"Questions:        {summary.total}")
    print(f"Hit rate @{TOP_K}:    {summary.hits}/{summary.total} = {summary.hit_rate:.0%}")
    print(f"Rank 1 rate:      {summary.rank1}/{summary.total} = {summary.rank1_rate:.0%}")
    print(f"MRR:              {summary.mrr:.3f}")
    missed = [q.id for q, r in zip(questions, ranks) if not is_hit(r)]
    if missed:
        print(f"Missed: {', '.join(missed)}")


if __name__ == "__main__":
    main()
