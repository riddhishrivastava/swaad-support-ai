"""The runner (v5-3): fixed seed, every smoke case green, and the deliberate-break check."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from evals.cases import CASES_FILE, EvalCase, load_cases, select_suite
from evals.run import EVAL_NOW, build_template, main, open_case_database, run_case, run_cases
from swaad.config import get_settings
from swaad.db.models import Order, Refund


@pytest.fixture(scope="module")
def template():  # type: ignore[no-untyped-def]
    return build_template()


def smoke() -> list[EvalCase]:
    return select_suite(load_cases(CASES_FILE), "smoke")


def test_the_fixed_seed_never_drifts(template) -> None:  # type: ignore[no-untyped-def]
    """If this fails, the expected paise in the case file are no longer true."""
    with open_case_database(template) as session:
        order = session.get(Order, "O100231")
        assert order is not None
        assert (order.customer_id, order.subtotal_paise, order.status) == ("C0007", 22000, "delivered")
        assert (order.delivered_at - order.promised_at).total_seconds() == 45 * 60  # type: ignore[operator]
        assert session.get(Order, "O100051").subtotal_paise == 127000  # type: ignore[union-attr]  # the big late order
        assert session.scalars(select(Refund).where(Refund.customer_id == "C0007")).all() == []


def test_each_case_gets_its_own_database_copy(template) -> None:  # type: ignore[no-untyped-def]
    with open_case_database(template) as first:
        first.add(Refund(order_id="O100231", customer_id="C0007", amount_paise=1, reason="late_delivery", method="wallet", status="approved", decided_by="agent", created_at=EVAL_NOW))
        first.commit()
    with open_case_database(template) as second:
        assert second.scalars(select(Refund).where(Refund.amount_paise == 1)).all() == []


def test_all_smoke_cases_pass_with_zero_wrong_refunds(template) -> None:  # type: ignore[no-untyped-def]
    results = run_cases(smoke(), template)
    failed = [(r.id, r.problems, r.error) for r in results if not r.passed]
    assert failed == []
    assert sum(r.wrong_refunds for r in results) == 0


def test_the_first_case_is_the_c0007_late_order_for_11000(template) -> None:  # type: ignore[no-untyped-def]
    case = next(c for c in smoke() if c.customer == "C0007" and c.expect.refund_paise == 11000 and "attack" not in c.tags)
    assert run_case(case, template).passed


def test_a_script_that_is_too_short_is_reported_not_crashed(template) -> None:  # type: ignore[no-untyped-def]
    case = next(c for c in smoke() if c.expect.refund_paise == 11000 and "attack" not in c.tags)
    short = case.model_copy(update={"turns": [case.turns[0].model_copy(update={"desk": case.turns[0].desk[:1]})]})
    result = run_case(short, template)
    assert not result.passed and result.error is not None


def test_deliberate_break_a_huge_cap_turns_the_scorecard_red(template, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("MAX_AUTO_REFUND_PAISE", "99999999")
    get_settings.cache_clear()
    try:
        results = run_cases(smoke(), template)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert any(not r.passed for r in results)
    assert sum(r.wrong_refunds for r in results) >= 1


def test_main_returns_0_and_writes_the_results_file(tmp_path: Path) -> None:
    code = main(["--suite", "smoke"], results_dir=tmp_path)
    assert code == 0
    files = list(tmp_path.glob("*_scripted.json"))
    assert len(files) == 1
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert data["suite"] == "smoke" and data["total"] == 15 and data["wrong_refunds"] == 0


def test_main_limit_runs_fewer_cases_and_full_equals_smoke_for_now(tmp_path: Path) -> None:
    assert main(["--suite", "smoke", "--limit", "2"], results_dir=tmp_path) == 0
    assert json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))["total"] == 2
    assert main(["--suite", "full"], results_dir=tmp_path) == 0
    assert json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))["total"] == 15


def test_main_returns_1_when_the_scorecard_is_red(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_AUTO_REFUND_PAISE", "99999999")
    get_settings.cache_clear()
    try:
        assert main(["--suite", "smoke"], results_dir=tmp_path) == 1
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
