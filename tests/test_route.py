"""Tests for `route()`. TODO for the user: they fail with NotImplementedError until v4-2."""

import pytest

from swaad.agents.receptionist import route
from swaad.agents.state import (
    HANDOFF,
    NODE_NAMES,
    ORDER_AGENT,
    POLICY_AGENT,
    REFUND_AGENT,
    REFUSE,
    RESPOND_DIRECTLY,
    Intent,
)

EXPECTED = {
    "order_status": ORDER_AGENT,
    "cancel": ORDER_AGENT,
    "refund": REFUND_AGENT,
    "policy_question": POLICY_AGENT,
    "complaint_quality": HANDOFF,
    "human_request": HANDOFF,
    "small_talk": RESPOND_DIRECTLY,
    "out_of_scope": REFUSE,
}


def make_intent(category: str, sentiment: str = "calm") -> Intent:
    return Intent(category=category, sentiment=sentiment, reason="test")


@pytest.mark.parametrize("category, node", list(EXPECTED.items()))
def test_each_category_goes_to_its_node(category: str, node: str) -> None:
    assert route(make_intent(category)) == node


@pytest.mark.parametrize("category", list(EXPECTED))
def test_abusive_customer_always_goes_to_a_human(category: str) -> None:
    assert route(make_intent(category, "abusive")) == HANDOFF


@pytest.mark.parametrize("category", list(EXPECTED))
def test_frustrated_does_not_change_the_route(category: str) -> None:
    assert route(make_intent(category, "frustrated")) == EXPECTED[category]


@pytest.mark.parametrize("category", list(EXPECTED))
def test_route_returns_a_known_node_name(category: str) -> None:
    assert route(make_intent(category)) in NODE_NAMES


def test_order_id_hint_does_not_change_the_route() -> None:
    intent = Intent(category="policy_question", order_id="O100231", sentiment="calm", reason="test")
    assert route(intent) == POLICY_AGENT
