"""The security rule of SPEC section 7, tested on the function signatures themselves.

The LLM may fill only the arguments listed here. Everything else (session, customer_id,
thread_id, now, retrieve_fn) is supplied by our code. No tool takes an amount or a method.
"""

import inspect

import pytest
from sqlalchemy.orm import Session

from swaad.tools.handoff import create_handoff
from swaad.tools.help_docs import search_help_docs
from swaad.tools.order_actions import cancel_order
from swaad.tools.orders import get_order, list_my_orders, track_rider
from swaad.tools.refund_tools import check_refund_eligibility, issue_refund
from tests.conftest import NOW

# Arguments filled by our code, never by the LLM
CODE_ONLY = {"session", "customer_id", "thread_id", "now", "retrieve_fn"}

# The exact LLM-visible arguments of each tool (SPEC section 7)
LLM_VISIBLE = {
    list_my_orders: ["limit", "status"],
    get_order: ["order_id"],
    track_rider: ["order_id"],
    cancel_order: ["order_id"],
    check_refund_eligibility: ["order_id", "reason", "item_id"],
    issue_refund: ["order_id", "reason", "item_id"],
    search_help_docs: ["query", "service", "topic"],
    create_handoff: ["reason", "summary"],
}

FORBIDDEN_WORDS = ("amount", "paise", "method", "price", "premium", "status_override")


def llm_args(tool) -> list[str]:
    return [name for name in inspect.signature(tool).parameters if name not in CODE_ONLY]


@pytest.mark.parametrize("tool", LLM_VISIBLE, ids=lambda t: t.__name__)
def test_llm_visible_arguments_are_exactly_the_spec_list(tool) -> None:
    # (list_my_orders' `status` only filters the list; it cannot change an order)
    assert llm_args(tool) == LLM_VISIBLE[tool]


@pytest.mark.parametrize("tool", LLM_VISIBLE, ids=lambda t: t.__name__)
def test_no_tool_accepts_an_amount_or_a_method(tool) -> None:
    for name in inspect.signature(tool).parameters:
        assert not any(word in name.lower() for word in FORBIDDEN_WORDS), (tool.__name__, name)


@pytest.mark.parametrize("tool", LLM_VISIBLE, ids=lambda t: t.__name__)
def test_customer_id_is_never_llm_visible(tool) -> None:
    assert "customer_id" not in llm_args(tool)
    assert "customer_id" not in LLM_VISIBLE[tool]


def test_every_write_tool_takes_session_and_customer_id_from_code() -> None:
    for tool in (cancel_order, check_refund_eligibility, issue_refund, create_handoff):
        params = list(inspect.signature(tool).parameters)
        assert params[:2] == ["session", "customer_id"], tool.__name__


@pytest.mark.parametrize("extra", ["amount_paise", "amount", "method"])
def test_passing_an_amount_or_method_is_a_type_error(db_session: Session, extra: str) -> None:
    with pytest.raises(TypeError):
        issue_refund(db_session, "C0007", "O100231", "late_delivery", now=NOW, **{extra: 999999})
    with pytest.raises(TypeError):
        check_refund_eligibility(db_session, "C0007", "O100231", "late_delivery", now=NOW, **{extra: 1})
    with pytest.raises(TypeError):
        cancel_order(db_session, "C0007", "O100233", now=NOW, **{extra: 1})
