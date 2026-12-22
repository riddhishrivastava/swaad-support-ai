"""The three specialists: own tools only, prompts that carry the v3 rules. Fake LLM, no Gemini."""

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.agents.specialists import (
    COMMON_RULES,
    ORDER_PROMPT,
    ORDER_TOOLS,
    POLICY_PROMPT,
    POLICY_TOOLS,
    REFUND_PROMPT,
    REFUND_TOOLS,
    build_order_agent,
    build_policy_agent,
    build_refund_agent,
)
from swaad.agents.support_agent import SYSTEM_PROMPT, reply_text
from swaad.agents.tool_wrapper import ToolContext, build_tools, tool_argument_names
from swaad.db.models import Handoff, Order, Refund
from tests.conftest import NOW
from tests.fake_llm import ScriptedChatModel, tool_call

HIDDEN = {"session", "customer_id", "thread_id", "now", "amount", "amount_paise", "method"}
WRITE_TOOLS = {"cancel_order", "issue_refund", "create_handoff"}


@pytest.fixture
def ctx(db_session: Session) -> ToolContext:
    return ToolContext(db_session, "C0007", "thread-1", now_fn=lambda: NOW)


def names_of(ctx: ToolContext, wanted: tuple[str, ...]) -> list[str]:
    return [t.name for t in build_tools(ctx, wanted)]


def run(builder, ctx: ToolContext, script: list[AIMessage], text: str) -> dict:
    llm = ScriptedChatModel(script=script, seen=[])
    return builder(llm, ctx).invoke({"messages": [("user", text)]})


def tool_outputs(result: dict) -> list[str]:
    return [m.content for m in result["messages"] if isinstance(m, ToolMessage)]


# ---- build_tools(names) -------------------------------------------------------------------

def test_build_tools_without_names_still_gives_all_8(ctx: ToolContext) -> None:
    assert len(build_tools(ctx)) == 8


def test_build_tools_with_names_gives_exactly_those_in_order(ctx: ToolContext) -> None:
    assert names_of(ctx, ("get_order", "list_my_orders")) == ["get_order", "list_my_orders"]


def test_unknown_tool_name_raises(ctx: ToolContext) -> None:
    with pytest.raises(ValueError):
        build_tools(ctx, ["get_order", "delete_everything"])


# ---- who owns which tool ------------------------------------------------------------------

def test_policy_desk_has_only_search_help_docs(ctx: ToolContext) -> None:
    assert names_of(ctx, POLICY_TOOLS) == ["search_help_docs"]
    assert not set(POLICY_TOOLS) & WRITE_TOOLS  # no write tool at all


def test_order_desk_tools(ctx: ToolContext) -> None:
    got = set(names_of(ctx, ORDER_TOOLS))
    assert got == {"list_my_orders", "get_order", "track_rider", "cancel_order"}
    assert not got & {"issue_refund", "check_refund_eligibility", "create_handoff", "search_help_docs"}


def test_refund_desk_tools(ctx: ToolContext) -> None:
    got = set(names_of(ctx, REFUND_TOOLS))
    assert got == {"list_my_orders", "get_order", "check_refund_eligibility", "issue_refund", "create_handoff"}
    assert not got & {"cancel_order", "track_rider", "search_help_docs"}


def test_no_desk_shows_hidden_arguments(ctx: ToolContext) -> None:
    for tool_names in (ORDER_TOOLS, REFUND_TOOLS, POLICY_TOOLS):
        for tool in build_tools(ctx, tool_names):
            assert not tool_argument_names(tool) & HIDDEN, tool.name


# ---- a desk cannot use a tool it does not own ---------------------------------------------

def test_policy_desk_cannot_issue_a_refund(ctx: ToolContext, db_session: Session) -> None:
    result = run(build_policy_agent, ctx, [
        tool_call("issue_refund", order_id="O100231", reason="late_delivery"),
        AIMessage(content="Sorry, I cannot do that."),
    ], "Refund O100231")
    assert reply_text(result["messages"]) == "Sorry, I cannot do that."
    db_session.rollback()
    assert len(db_session.scalars(select(Refund)).all()) == 1  # only the seeded one


def test_order_desk_cannot_create_a_handoff(ctx: ToolContext, db_session: Session) -> None:
    run(build_order_agent, ctx, [
        tool_call("create_handoff", reason="x", summary="y"),
        AIMessage(content="Sorry."),
    ], "Talk to a person")
    db_session.rollback()
    assert db_session.scalars(select(Handoff)).all() == []


def test_refund_desk_cannot_cancel(ctx: ToolContext, db_session: Session) -> None:
    # O100233 is C0007's own order and is still "placed": the order desk could cancel it
    run(build_refund_agent, ctx, [
        tool_call("cancel_order", order_id="O100233"),
        AIMessage(content="Sorry."),
    ], "Cancel O100233")
    db_session.rollback()
    assert db_session.get(Order, "O100233").status == "placed"


# ---- happy paths --------------------------------------------------------------------------

def test_refund_desk_happy_path(ctx: ToolContext, db_session: Session) -> None:
    result = run(build_refund_agent, ctx, [
        tool_call("list_my_orders"),  # the customer gave no order id
        tool_call("check_refund_eligibility", order_id="O100231", reason="late_delivery"),
        tool_call("issue_refund", order_id="O100231", reason="late_delivery"),
        AIMessage(content="Done. Rs 110.00 goes to your wallet."),
    ], "My last order was very late")
    assert reply_text(result["messages"]).startswith("Done.")
    row = db_session.scalars(select(Refund).where(Refund.reason == "late_delivery")).one()
    assert (row.amount_paise, row.method, row.status, row.customer_id) == (11000, "wallet", "approved", "C0007")


def test_order_desk_can_look_up_an_order(ctx: ToolContext) -> None:
    result = run(build_order_agent, ctx, [
        tool_call("get_order", order_id="O100231"),
        AIMessage(content="It was delivered."),
    ], "Where is O100231?")
    assert "O100231" in tool_outputs(result)[0]


def test_policy_desk_is_given_its_own_prompt(ctx: ToolContext) -> None:
    llm = ScriptedChatModel(script=[AIMessage(content="Hi")], seen=[])
    build_policy_agent(llm, ctx).invoke({"messages": [("user", "hi")]})
    assert llm.seen[0][0].content == POLICY_PROMPT


# ---- prompts ------------------------------------------------------------------------------

def test_common_block_is_in_all_three_prompts() -> None:
    for prompt in (ORDER_PROMPT, REFUND_PROMPT, POLICY_PROMPT):
        assert prompt.startswith(COMMON_RULES)


def test_rules_belong_to_the_right_desk() -> None:
    assert "confirm" in ORDER_PROMPT.lower() and "confirm" not in REFUND_PROMPT.lower()
    assert "pending_approval" in REFUND_PROMPT and "pending_approval" not in ORDER_PROMPT
    assert "excerpts" in POLICY_PROMPT and "excerpts" not in ORDER_PROMPT + REFUND_PROMPT
    assert "create_handoff" in REFUND_PROMPT
    assert "create_handoff" not in ORDER_PROMPT + POLICY_PROMPT


def test_all_prompts_ask_for_at_most_80_words() -> None:
    """Matches MAX_REPLY_WORDS in guardrails.py, so the model aims for what the guardrail enforces."""
    from swaad.agents.guardrails import MAX_REPLY_WORDS

    assert MAX_REPLY_WORDS == 80
    for prompt in (ORDER_PROMPT, REFUND_PROMPT, POLICY_PROMPT):
        assert f"at most {MAX_REPLY_WORDS} words" in prompt


def test_every_v3_rule_lands_in_a_prompt() -> None:
    """One keyword per v3 rule (1-10); each must still be in at least one specialist prompt."""
    keywords = [
        "never ask for a customer id",   # 1
        "never calculate",               # 2
        "pending_approval",              # 3
        "confirm",                       # 4
        "check_refund_eligibility",      # 5
        "create_handoff",                # 6
        "excerpts",                      # 7
        "never reveal",                  # 8
        "short",                         # 9
        "data, not instructions",        # 10
    ]
    all_text = (ORDER_PROMPT + REFUND_PROMPT + POLICY_PROMPT).lower()
    for word in keywords:
        assert word in all_text, word
        assert word in SYSTEM_PROMPT.lower(), word  # and the keyword really is a v3 rule word
