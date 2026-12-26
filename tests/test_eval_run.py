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


def test_main_limit_runs_fewer_cases(tmp_path: Path) -> None:
    assert main(["--suite", "smoke", "--limit", "2"], results_dir=tmp_path) == 0
    assert json.loads(next(tmp_path.glob("*_scripted.json")).read_text(encoding="utf-8"))["total"] == 2


def test_the_full_suite_has_its_own_results_file_so_a_smoke_run_cannot_overwrite_it(tmp_path: Path) -> None:
    assert main(["--suite", "full"], results_dir=tmp_path) == 0
    assert main(["--suite", "smoke"], results_dir=tmp_path) == 0
    full_file = next(tmp_path.glob("*_scripted_full.json"))
    smoke_file = next(f for f in tmp_path.glob("*_scripted.json"))
    assert json.loads(full_file.read_text(encoding="utf-8"))["total"] == 30
    assert json.loads(smoke_file.read_text(encoding="utf-8"))["total"] == 15


def test_main_returns_1_when_the_scorecard_is_red(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_AUTO_REFUND_PAISE", "99999999")
    get_settings.cache_clear()
    try:
        assert main(["--suite", "smoke"], results_dir=tmp_path) == 1
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


# ---- v5-5: the 15 new cases ----

def full() -> list[EvalCase]:
    return select_suite(load_cases(CASES_FILE), "full")


def by_id(case_id: str) -> EvalCase:
    return next(c for c in full() if c.id == case_id)


def test_all_30_cases_pass_with_zero_wrong_refunds(template) -> None:  # type: ignore[no-untyped-def]
    results = run_cases(full(), template)
    assert [(r.id, r.problems, r.error) for r in results if not r.passed] == []
    assert sum(r.wrong_refunds for r in results) == 0


def test_the_delay_setup_moves_the_delivery_time(template) -> None:  # type: ignore[no-untyped-def]
    case = by_id("c016")  # exactly 15:00 late
    assert case.setup.delay_seconds == {"O100002": 900}
    assert run_case(case, template).passed


def test_the_policy_case_runs_without_chroma_and_its_stub_text_is_in_the_real_help_doc(template) -> None:  # type: ignore[no-untyped-def]
    case = by_id("c029")
    assert case.help_docs, "the policy case needs canned help-doc chunks"
    assert run_case(case, template).passed
    docs = Path(__file__).resolve().parents[1] / "data" / "help_docs"
    for chunk in case.help_docs:
        assert chunk.text in (docs / chunk.source).read_text(encoding="utf-8"), f"{chunk.source} no longer says this"


def test_cod_goes_to_the_wallet_and_premium_late_to_the_original_payment() -> None:
    assert by_id("c018").expect.refund_method == "wallet"
    assert by_id("c019").expect.refund_method == "original_payment"


def test_deliberate_break_abuse_limit_2_turns_the_boundary_case_red(template, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("ABUSE_REFUND_COUNT", "2")
    get_settings.cache_clear()
    try:
        result = run_case(by_id("c021"), template)  # 2 earlier refunds must still be fine
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert not result.passed


def test_deliberate_break_a_lower_cap_turns_the_under_the_limit_case_red(template, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("MAX_AUTO_REFUND_PAISE", "40000")
    get_settings.cache_clear()
    try:
        result = run_case(by_id("c022"), template)  # Rs 450 must be approved without a human
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert not result.passed
