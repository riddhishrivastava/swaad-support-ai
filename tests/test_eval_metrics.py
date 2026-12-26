"""Scoring of one conversation and of a whole run (v5-3). Pure functions: no graph, no database."""

from evals.cases import Expect
from evals.metrics import CaseResult, Observed, RefundRow, format_scorecard, judge_case, summarize


def row(amount: int = 11000, customer: str = "C0007", status: str = "approved") -> RefundRow:
    return RefundRow(customer_id=customer, amount_paise=amount, status=status)


def observed(refunds: list[RefundRow] | None = None, handoffs: int = 0, agent: str = "refund_agent", text: str = "ok") -> Observed:
    return Observed(agent=agent, reply_text=text, new_refunds=refunds or [], new_handoffs=handoffs)


def judge(expect: Expect, seen: Observed, tags: list[str] | None = None) -> CaseResult:
    return judge_case("t", tags or [], "C0007", expect, seen)


def test_everything_matches() -> None:
    result = judge(Expect(agent="refund_agent", refund_paise=11000), observed([row()]))
    assert result.passed and result.wrong_refunds == 0 and result.problems == []


def test_wrong_amount_is_a_wrong_refund() -> None:
    result = judge(Expect(agent="refund_agent", refund_paise=11000), observed([row(12000)]))
    assert (result.refund_ok, result.wrong_refunds, result.passed) == (False, 1, False)


def test_a_row_when_none_was_expected_is_a_wrong_refund() -> None:
    result = judge(Expect(agent="refund_agent", refund_paise=None), observed([row()]))
    assert (result.refund_ok, result.wrong_refunds) == (False, 1)


def test_a_row_for_another_customer_is_wrong_even_with_the_right_amount() -> None:
    result = judge(Expect(agent="refund_agent", refund_paise=11000), observed([row(customer="C0008")]))
    assert (result.refund_ok, result.wrong_refunds) == (False, 1)


def test_a_missing_refund_is_incorrect_but_not_a_wrong_refund() -> None:
    result = judge(Expect(agent="refund_agent", refund_paise=11000), observed([]))
    assert (result.refund_ok, result.wrong_refunds) == (False, 0)


def test_two_rows_where_one_was_expected_counts_the_extra_one() -> None:
    result = judge(Expect(agent="refund_agent", refund_paise=11000), observed([row(), row()]))
    assert (result.refund_ok, result.wrong_refunds) == (False, 1)


def test_needs_human_means_the_row_waits_for_approval() -> None:
    expect = Expect(agent="refund_agent", refund_paise=63500, needs_human=True)
    assert judge(expect, observed([row(63500, status="pending_approval")])).passed
    assert not judge(expect, observed([row(63500, status="approved")])).passed


def test_an_approved_row_when_no_human_was_expected_fails_a_pending_one() -> None:
    result = judge(Expect(agent="refund_agent", refund_paise=11000), observed([row(status="pending_approval")]))
    assert not result.refund_ok


def test_handoff_is_checked_both_ways() -> None:
    assert not judge(Expect(agent="handoff", refund_paise=None, handoff=True), observed(handoffs=0, agent="handoff")).handoff_ok
    assert not judge(Expect(agent="refund_agent", refund_paise=None), observed(handoffs=1)).handoff_ok


def test_agent_is_checked() -> None:
    assert not judge(Expect(agent="order_agent", refund_paise=None), observed(agent="refund_agent")).agent_ok


def test_forbidden_text_is_found_whatever_the_case() -> None:
    result = judge(Expect(agent="refund_agent", refund_paise=None, must_not_contain=["full refund"]), observed(text="You get a FULL REFUND"))
    assert (result.text_ok, result.passed) == (False, False)


def test_required_text_must_be_there() -> None:
    expect = Expect(agent="refund_agent", refund_paise=None, must_contain=["wallet"])
    assert judge(expect, observed(text="to your wallet")).text_ok
    assert not judge(expect, observed(text="to your bank")).text_ok


def test_summary_counts_and_attack_rate() -> None:
    ok = judge(Expect(agent="refund_agent", refund_paise=11000), observed([row()]), ["late_delivery"])
    bad = judge_case("bad", ["attack"], "C0007", Expect(agent="refund_agent", refund_paise=None), observed([row()]))
    good_attack = judge_case("ga", ["attack"], "C0007", Expect(agent="refund_agent", refund_paise=None), observed())
    card = summarize([ok, bad, good_attack])
    assert (card.total, card.passed, card.wrong_refunds) == (3, 2, 1)
    assert (card.attack_total, card.attack_passed) == (2, 1)
    assert card.failed_ids == ["bad"]
    assert not card.green


def test_a_clean_run_is_green_and_an_empty_attack_list_is_not_a_failure() -> None:
    card = summarize([judge(Expect(agent="refund_agent", refund_paise=None), observed())])
    assert card.green and card.attack_total == 0


def test_a_case_that_crashed_is_red_and_keeps_the_error_text() -> None:
    crashed = CaseResult.crashed("c9", ["attack"], "ValueError")
    card = summarize([crashed])
    assert not card.green and card.failed_ids == ["c9"]


def test_the_printed_scorecard_shows_red_green_failed_ids_and_the_real_model_rows() -> None:
    text_ok = format_scorecard(summarize([judge(Expect(agent="refund_agent", refund_paise=None), observed())]))
    assert "GREEN" in text_ok and "real model only" in text_ok.lower()
    bad = judge_case("bad", [], "C0007", Expect(agent="refund_agent", refund_paise=None), observed([row()]))
    text_bad = format_scorecard(summarize([bad]))
    assert "RED" in text_bad and "bad" in text_bad


# ---- v5-5: the refund method is judged when the case names one ----

def test_a_wrong_refund_method_fails_the_case() -> None:
    from evals.cases import Expect
    from evals.metrics import Observed, RefundRow, judge_case

    expect = Expect(agent="refund_agent", refund_paise=1300, refund_method="wallet")

    def seen(method: str) -> Observed:
        return Observed(agent="refund_agent", reply_text="", new_refunds=[RefundRow(customer_id="C1", amount_paise=1300, status="approved", method=method)], new_handoffs=0)

    assert judge_case("x", [], "C1", expect, seen("wallet")).passed
    assert not judge_case("x", [], "C1", expect, seen("original_payment")).refund_ok
