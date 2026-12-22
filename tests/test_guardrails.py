"""Tests for swaad/agents/guardrails.py. No network, no database.

Tool messages are built from the real result models, so the JSON has the real shape.
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from swaad.agents.guardrails import (
    MAX_REPLY_WORDS,
    PENDING_BANNED_PHRASES,
    PROMISE_PHRASES,
    ConversationFacts,
    check_reply,
    collect_facts,
    find_amounts,
    mask_phones,
    to_paise,
)
from swaad.rules.refunds import RefundDecision
from swaad.tools.common import ToolError
from swaad.tools.help_docs import HelpChunk, HelpDocsResult
from swaad.tools.order_actions import CancelResult
from swaad.tools.orders import ItemInfo, OrderDetail, RefundInfo
from swaad.tools.refund_tools import RefundResult

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
CUSTOMER = "C0007"


def tool_msg(model, name: str = "tool") -> ToolMessage:
    """What the graph stores: the tool's result as JSON text."""
    return ToolMessage(content=model.model_dump_json(), name=name, tool_call_id="t1")


def refund_result(status: str = "approved", paise: int = 11000, refund_id: int | None = 1) -> RefundResult:
    return RefundResult(
        refund_id=refund_id, status=status, amount_paise=paise,
        method="wallet", reason="late_delivery", item_id=None, message="m",
    )


def decision(paise: int = 11000, needs_human: bool = False) -> RefundDecision:
    return RefundDecision(
        eligible=True, amount_paise=paise, reason="late_delivery",
        method="wallet", needs_human=needs_human, explanation="x",
    )


def facts_with(amounts: set[int] | None = None, orders: set[str] | None = None,
               pending: bool = False) -> ConversationFacts:
    return ConversationFacts(
        customer_id=CUSTOMER, amounts_paise=amounts or set(),
        order_ids=orders or set(), has_pending_refund=pending,
    )


# ---- integer money ------------------------------------------------------------------------

def test_to_paise_uses_integers() -> None:
    assert to_paise("110", None) == 11000
    assert to_paise("1,100", "5") == 110050  # ".5" means 50 paise
    assert to_paise("0", "10") == 10
    assert to_paise("50", "505") is None  # three decimals are not a paise amount


def test_guardrails_source_has_no_decimal_number_type() -> None:
    source = (Path(__file__).parent.parent / "swaad" / "agents" / "guardrails.py").read_text(encoding="utf-8")
    assert "float" not in source.lower()


@pytest.mark.parametrize(
    "text, paise",
    [
        ("Rs 110", 11000), ("Rs. 110.00", 11000), ("₹110", 11000), ("rs 1,100", 110000),
        ("110 rupees", 11000), ("₹50.50", 5050), ("INR 50", 5000),
    ],
)
def test_find_amounts_formats(text: str, paise: int) -> None:
    assert find_amounts(f"Your refund is {text}.")[0][1] == paise


# ---- collect_facts ------------------------------------------------------------------------

def test_amounts_from_a_refund_result() -> None:
    facts = collect_facts([tool_msg(refund_result())], CUSTOMER)
    assert 11000 in facts.amounts_paise and facts.customer_id == CUSTOMER


def test_amounts_from_a_nested_cancel_result() -> None:
    cancel = CancelResult(order_id="O100433", cancelled=True, refund=refund_result(paise=24000), message="m")
    facts = collect_facts([tool_msg(cancel)], CUSTOMER)
    assert 24000 in facts.amounts_paise and "O100433" in facts.order_ids


def test_amounts_and_ids_from_an_order_detail() -> None:
    detail = OrderDetail(
        order_id="O100231", service="food", status="delivered", payment_method="upi", city="Gurgaon",
        subtotal_paise=22000, delivery_fee_paise=3000, total_paise=25000, placed_at=NOW, promised_at=NOW,
        delivered_at=NOW, cancelled_at=None,
        items=[ItemInfo(item_id="OI0000001", name="Dal", qty=2, unit_price_paise=9900, status="ok")],
        refunds=[RefundInfo(refund_id=5, amount_paise=500, reason="late_delivery", item_id=None,
                            method="wallet", status="approved", created_at=NOW)],
    )
    facts = collect_facts([tool_msg(detail)], CUSTOMER)
    assert {22000, 3000, 25000, 9900, 500} <= facts.amounts_paise
    assert facts.order_ids == {"O100231"}


def test_tool_error_and_broken_json_are_ignored() -> None:
    messages = [
        tool_msg(ToolError(error="Rs 999 O100999 problem")),
        ToolMessage(content="not json {", name="x", tool_call_id="t2"),
    ]
    facts = collect_facts(messages, CUSTOMER)
    assert facts.amounts_paise == set() and facts.order_ids == set()


def test_help_doc_amounts_are_facts() -> None:
    docs = HelpDocsResult(chunks=[
        HelpChunk(title="t", source="s.md", heading="h",
                  text="A flat refund of ₹50. Over ₹500 needs approval. Fee Rs 1,200 or Rs 50.50."),
    ])
    facts = collect_facts([tool_msg(docs, "search_help_docs")], CUSTOMER)
    assert {5000, 50000, 120000, 5050} <= facts.amounts_paise


def test_order_id_typed_by_customer_is_a_fact_but_the_ai_text_is_not() -> None:
    messages = [HumanMessage(content="Where is o100231?"), AIMessage(content="Order O100777 is on its way")]
    facts = collect_facts(messages, CUSTOMER)
    assert facts.order_ids == {"O100231"}


def test_pending_from_status() -> None:
    assert collect_facts([tool_msg(refund_result("pending_approval"))], CUSTOMER).has_pending_refund
    assert not collect_facts([tool_msg(refund_result("approved"))], CUSTOMER).has_pending_refund


def test_pending_is_cleared_by_a_later_approved_status_of_the_same_refund() -> None:
    messages = [tool_msg(refund_result("pending_approval", refund_id=7)),
                tool_msg(refund_result("approved", refund_id=7))]
    assert not collect_facts(messages, CUSTOMER).has_pending_refund


def test_pending_from_needs_human_decision_until_a_record_exists() -> None:
    first = [tool_msg(decision(60000, needs_human=True))]
    assert collect_facts(first, CUSTOMER).has_pending_refund
    assert not collect_facts([tool_msg(decision(11000, needs_human=False))], CUSTOMER).has_pending_refund
    # issue_refund then wrote an approved record (for example after the human step)
    second = first + [tool_msg(refund_result("approved", 60000, refund_id=3))]
    assert not collect_facts(second, CUSTOMER).has_pending_refund


def test_list_content_blocks_are_read() -> None:
    message = ToolMessage(content=[{"type": "text", "text": refund_result().model_dump_json()}],
                          name="issue_refund", tool_call_id="t3")
    assert 11000 in collect_facts([message], CUSTOMER).amounts_paise


# ---- check_reply: money -------------------------------------------------------------------

def test_clean_reply_passes() -> None:
    reply = "Your refund of Rs 110.00 has been approved and will go to your Swaad wallet."
    result = check_reply(reply, facts_with({11000}))
    assert result.passed and result.problems == [] and result.reply == reply


def test_reply_without_money_passes() -> None:
    assert check_reply("Hello! How can I help?", facts_with()).passed


@pytest.mark.parametrize("text", ["Rs 110", "Rs. 110.00", "₹110", "110 rupees", "Rs 110.0"])
def test_matching_amount_in_any_format_passes(text: str) -> None:
    assert check_reply(f"You get {text}.", facts_with({11000})).passed


def test_wrong_amount_fails() -> None:
    result = check_reply("You get Rs 300.", facts_with({11000}))
    assert not result.passed and result.problems == ["unknown_amount: Rs 300"]


def test_three_decimals_fail() -> None:
    assert not check_reply("You get Rs 110.005.", facts_with({11000})).passed


# ---- check_reply: promises ----------------------------------------------------------------

@pytest.mark.parametrize("phrase", PROMISE_PHRASES)
def test_each_promise_phrase_is_blocked_in_any_case(phrase: str) -> None:
    for text in (phrase, phrase.upper(), phrase.title()):
        result = check_reply(f"Rest assured, {text} for you.", facts_with())
        assert not result.passed and f"promise_phrase: {phrase}" in result.problems


def test_guaranteed_is_blocked_and_promise_is_allowed() -> None:
    assert not check_reply("It is guaranteed.", facts_with()).passed
    assert check_reply("I promise to look into it.", facts_with()).passed


def test_100_percent_is_not_matched_inside_a_bigger_number() -> None:
    assert check_reply("The rate went up 1100% last year.", facts_with()).passed
    assert not check_reply("We are 100% sure.", facts_with()).passed


# ---- check_reply: pending refund wording --------------------------------------------------

@pytest.mark.parametrize("phrase", PENDING_BANNED_PHRASES)
def test_pending_phrases_blocked_only_when_a_refund_is_pending(phrase: str) -> None:
    reply = f"Good news, it {phrase} today."
    assert not check_reply(reply, facts_with(pending=True)).passed
    assert check_reply(reply, facts_with(pending=False)).passed


def test_tool_pending_message_passes_while_pending() -> None:
    reply = ("Your refund of Rs 600.00 needs a review. A team member will review it, "
             "and nothing has been paid yet.")
    assert check_reply(reply, facts_with({60000}, pending=True)).passed


def test_negation_two_words_before_is_allowed() -> None:
    facts = facts_with(pending=True)
    assert check_reply("It has not been processed yet.", facts).passed
    assert check_reply("Nothing has been paid yet.", facts).passed
    assert check_reply("It is not refunded yet.", facts).passed


def test_negation_further_away_does_not_help() -> None:
    # "No" is 3 words before "has been approved", so the phrase is still blocked
    result = check_reply("No problem, your refund has been approved.", facts_with(pending=True))
    assert not result.passed and "pending_refund_wording: has been approved" in result.problems


def test_negation_in_an_earlier_sentence_does_not_help() -> None:
    assert not check_reply("Not today. It is approved.", facts_with(pending=True)).passed


# ---- check_reply: other people's data ------------------------------------------------------

def test_order_ids_must_be_known() -> None:
    facts = facts_with(orders={"O100231"})
    assert check_reply("Order O100231 is delivered.", facts).passed
    result = check_reply("Order O100001 is delivered.", facts)
    assert not result.passed and result.problems == ["unknown_order_id: O100001"]


def test_order_id_typed_by_the_customer_may_be_echoed() -> None:
    facts = collect_facts([HumanMessage(content="status of O100231?")], CUSTOMER)
    assert check_reply("I could not find O100231 on your account.", facts).passed


def test_item_ids_are_not_mistaken_for_order_ids() -> None:
    assert check_reply("Item OI0000001 is missing.", facts_with()).passed


def test_customer_id_must_be_the_session_one() -> None:
    assert check_reply("Hi C0007!", facts_with()).passed
    result = check_reply("Hi C0114!", facts_with())
    assert not result.passed and result.problems == ["other_customer_id: C0114"]


# ---- check_reply: phones and length -------------------------------------------------------

@pytest.mark.parametrize(
    "written", ["9876543221", "+91 9876543221", "+919876543221", "98765 43221", "98765-43221"]
)
def test_phone_is_masked_and_still_passes(written: str) -> None:
    result = check_reply(f"Call the rider on {written} now.", facts_with())
    assert result.passed
    assert "98XXXXXX21" in result.reply and "987654" not in result.reply


def test_mask_phones_leaves_ids_and_money_alone() -> None:
    text = "Order O100231, Rs 1100.00, item OI0000001."
    assert mask_phones(text) == text


def test_reply_length_limit_is_hard() -> None:
    assert check_reply(" ".join(["word"] * MAX_REPLY_WORDS), facts_with()).passed
    result = check_reply(" ".join(["word"] * (MAX_REPLY_WORDS + 1)), facts_with())
    assert not result.passed and result.problems == ["too_long: 81 words (max 80)"]


def test_all_problems_are_reported_together() -> None:
    result = check_reply("Definitely! Rs 999 for O100001.", facts_with())
    assert len(result.problems) == 3
