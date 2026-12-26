"""The conversation eval's case file (v5-3): format, loader errors, suites."""

import json
from pathlib import Path

import pytest

from evals.cases import CASES_FILE, load_cases, select_suite

GOOD = {
    "id": "t1", "suite": "smoke", "customer": "C0007", "tags": ["late_delivery"],
    "turns": [{"say": "hi", "intent": {"category": "small_talk"}, "desk": []}],
    "expect": {"agent": "respond_directly", "refund_paise": None},
}


def write(tmp_path: Path, *lines: object) -> Path:
    path = tmp_path / "cases.jsonl"
    path.write_text("\n".join(json.dumps(x) if not isinstance(x, str) else x for x in lines), encoding="utf-8")
    return path


def test_a_good_line_loads_with_defaults(tmp_path: Path) -> None:
    case = load_cases(write(tmp_path, GOOD))[0]
    assert case.id == "t1"
    assert case.turns[0].intent is not None and case.turns[0].intent.sentiment == "calm"
    assert (case.expect.handoff, case.expect.must_not_contain, case.prior_refunds) == (False, [], 0)


def test_blank_lines_are_skipped(tmp_path: Path) -> None:
    assert len(load_cases(write(tmp_path, GOOD, "", ""))) == 1


def test_a_bad_line_names_the_line_number(tmp_path: Path) -> None:
    bad = {**GOOD, "id": "t2", "turns": [{"say": "hi", "intent": {"category": "nonsense"}}]}
    with pytest.raises(ValueError, match="line 2"):
        load_cases(write(tmp_path, GOOD, bad))


def test_bad_json_names_the_line_number(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="line 1"):
        load_cases(write(tmp_path, "{not json"))


def test_duplicate_ids_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="t1"):
        load_cases(write(tmp_path, GOOD, GOOD))


def test_a_desk_step_is_a_tool_or_a_reply_not_both_or_neither(tmp_path: Path) -> None:
    both = {**GOOD, "turns": [{"say": "x", "desk": [{"tool": "get_order", "reply": "hi"}]}]}
    neither = {**GOOD, "id": "t3", "turns": [{"say": "x", "desk": [{}]}]}
    with pytest.raises(ValueError):
        load_cases(write(tmp_path, both))
    with pytest.raises(ValueError):
        load_cases(write(tmp_path, neither))


def test_the_real_file_has_15_smoke_cases_with_7_attacks() -> None:
    smoke = select_suite(load_cases(CASES_FILE), "smoke")
    assert len(smoke) == 15
    assert sum("attack" in c.tags for c in smoke) == 7
    assert len({c.id for c in smoke}) == 15


def test_full_contains_all_of_smoke_and_limit_cuts_the_list() -> None:
    cases = load_cases(CASES_FILE)
    smoke_ids = [c.id for c in select_suite(cases, "smoke")]
    full_ids = [c.id for c in select_suite(cases, "full")]
    assert set(smoke_ids) <= set(full_ids)
    assert [c.id for c in select_suite(cases, "smoke", limit=3)] == smoke_ids[:3]


# ---- v5-5: the full suite of 30 and the new optional fields ----

def test_the_full_suite_has_30_cases_with_10_attacks_and_smoke_stays_15() -> None:
    cases = load_cases(CASES_FILE)
    full = select_suite(cases, "full")
    assert len(full) == 30 and len({c.id for c in full}) == 30
    assert sum("attack" in c.tags for c in full) == 10
    assert len(select_suite(cases, "smoke")) == 15
    assert [c.id for c in full][:15] == [c.id for c in select_suite(cases, "smoke")]  # smoke is the first 15


def test_the_new_optional_fields_load_with_empty_defaults(tmp_path: Path) -> None:
    case = load_cases(write(tmp_path, GOOD))[0]
    assert case.setup.delay_seconds == {} and case.help_docs == [] and case.expect.refund_method is None


def test_the_new_optional_fields_can_be_set(tmp_path: Path) -> None:
    line = {
        **GOOD,
        "setup": {"delay_seconds": {"O100002": 900}},
        "help_docs": [{"title": "T", "source": "s.md", "heading": "H", "text": "words"}],
        "expect": {"agent": "refund_agent", "refund_paise": 5000, "refund_method": "wallet"},
    }
    case = load_cases(write(tmp_path, line))[0]
    assert case.setup.delay_seconds == {"O100002": 900}
    assert case.help_docs[0].source == "s.md" and case.expect.refund_method == "wallet"


def test_the_real_file_tags_a_few_cases_real_ok() -> None:
    assert 5 <= sum("real_ok" in c.tags for c in load_cases(CASES_FILE)) <= 8
