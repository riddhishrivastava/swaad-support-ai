"""Tests for the pure scoring functions in scripts/eval_rag.py (no model, no Chroma)."""

import pytest

from scripts.eval_rag import (
    QUESTIONS_FILE,
    first_hit_rank,
    format_rank,
    is_hit,
    load_questions,
    summarize,
)

LATE = "refunds-late-delivery.md"


def test_rank_is_position_of_first_expected_chunk() -> None:
    found = ["a.md", "b.md", LATE, LATE]  # the worked example from the plan
    assert first_hit_rank([LATE], found) == 3


def test_rank_one() -> None:
    assert first_hit_rank([LATE], [LATE, "a.md"]) == 1


def test_no_match_is_none() -> None:
    assert first_hit_rank([LATE], ["a.md", "b.md"]) is None


def test_empty_results_is_none() -> None:
    assert first_hit_rank([LATE], []) is None


def test_any_expected_file_counts_best_rank_wins() -> None:
    found = ["a.md", "instamart-returns.md", LATE]
    assert first_hit_rank([LATE, "instamart-returns.md"], found) == 2


def test_is_hit_respects_k() -> None:
    assert is_hit(4, k=4)
    assert not is_hit(5, k=4)
    assert not is_hit(None)


def test_format_rank() -> None:
    assert format_rank(3) == "3"
    assert format_rank(None) == "MISS"
    assert format_rank(5) == "MISS"  # found, but outside the top 4


def test_summary_worked_example() -> None:
    summary = summarize([3, 1, 1, None])
    assert summary.total == 4
    assert summary.hits == 3
    assert summary.rank1 == 2
    assert summary.hit_rate == 0.75
    assert summary.rank1_rate == 0.5
    assert summary.mrr == pytest.approx((1 / 3 + 1 + 1 + 0) / 4)


def test_rank_outside_k_counts_as_miss_in_summary() -> None:
    summary = summarize([5, 2], k=4)
    assert summary.hits == 1
    assert summary.mrr == pytest.approx(0.25)  # only the rank-2 hit counts


def test_summary_of_nothing_does_not_divide_by_zero() -> None:
    summary = summarize([])
    assert summary.total == 0
    assert summary.hit_rate == 0.0
    assert summary.mrr == 0.0


def test_questions_file_loads() -> None:
    questions = load_questions()
    assert len(questions) >= 4
    assert len({q.id for q in questions}) == len(questions)  # ids are unique
    assert all(q.expected_sources for q in questions)


def test_expected_sources_exist_in_help_docs() -> None:
    docs = {p.name for p in (QUESTIONS_FILE.parent.parent / "data" / "help_docs").glob("*.md")}
    for q in load_questions():
        assert set(q.expected_sources) <= docs, q.id


def test_bad_line_gives_clear_error(tmp_path) -> None:
    bad = tmp_path / "q.jsonl"
    bad.write_text('{"id": "x"}\n', encoding="utf-8")  # missing fields
    with pytest.raises(ValueError, match="q.jsonl line 1"):
        load_questions(bad)


def test_blank_lines_are_skipped(tmp_path) -> None:
    good = tmp_path / "q.jsonl"
    good.write_text(
        '\n{"id": "x", "question": "q", "expected_sources": ["a.md"]}\n\n', encoding="utf-8"
    )
    assert len(load_questions(good)) == 1
