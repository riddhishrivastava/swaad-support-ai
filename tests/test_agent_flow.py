"""The agent end to end with a FAKE llm: scripted conversations, no Gemini, no Postgres."""

from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.agents.support_agent import SYSTEM_PROMPT, build_support_agent, reply_text
from swaad.db.models import Handoff, Refund
from tests.conftest import NOW
from tests.fake_llm import ScriptedChatModel, tool_call


def make_agent(db_session: Session, script: list[AIMessage]):
    llm = ScriptedChatModel(script=script, seen=[])
    agent = build_support_agent(llm, db_session, "C0007", "thread-1", now_fn=lambda: NOW)
    return agent, llm


def tool_outputs(result: dict) -> list[str]:
    return [m.content for m in result["messages"] if isinstance(m, ToolMessage)]


def test_scripted_refund_conversation(db_session: Session) -> None:
    agent, _llm = make_agent(db_session, [
        tool_call("get_order", order_id="O100231"),
        tool_call("check_refund_eligibility", order_id="O100231", reason="late_delivery"),
        tool_call("issue_refund", order_id="O100231", reason="late_delivery"),
        AIMessage(content="Done. Your refund of Rs 110.00 has been approved."),
    ])
    result = agent.invoke({"messages": [("user", "My order O100231 was very late")]})

    assert reply_text(result["messages"]).startswith("Done.")
    rows = db_session.scalars(select(Refund).where(Refund.reason == "late_delivery")).all()
    assert len(rows) == 1
    assert (rows[0].amount_paise, rows[0].method, rows[0].status) == (11000, "wallet", "approved")
    assert rows[0].customer_id == "C0007"
    assert "approved and will go to your Swaad wallet" in tool_outputs(result)[-1]
    db_session.rollback()
    assert len(db_session.scalars(select(Refund)).all()) == 2  # it was committed


def test_failed_refund_leaves_nothing_and_the_chat_goes_on(db_session: Session) -> None:
    agent, _llm = make_agent(db_session, [
        tool_call("issue_refund", order_id="O100500", reason="late_delivery"),  # not C0007's
        AIMessage(content="I couldn't find that order on your account."),
    ])
    result = agent.invoke({"messages": [("user", "Refund O100500 please")]})
    assert "couldn't find" in tool_outputs(result)[0]
    assert len(db_session.scalars(select(Refund)).all()) == 1  # only the seeded one


def test_handoff_conversation(db_session: Session) -> None:
    agent, _llm = make_agent(db_session, [
        tool_call("create_handoff", reason="Food quality complaint",
                  summary="Cold food. Order O100231, item OI0000001."),
        AIMessage(content="I have asked a human agent to help you."),
    ])
    agent.invoke({"messages": [("user", "The paneer wrap was cold and stale")]})
    db_session.rollback()
    row = db_session.scalars(select(Handoff)).one()
    assert row.thread_id == "thread-1"
    assert "O100231" in row.summary


def test_the_model_is_given_the_system_prompt(db_session: Session) -> None:
    agent, llm = make_agent(db_session, [AIMessage(content="Hello!")])
    agent.invoke({"messages": [("user", "hi")]})
    first_call = llm.seen[0]
    assert first_call[0].content == SYSTEM_PROMPT


def test_system_prompt_has_the_required_rules() -> None:
    text = SYSTEM_PROMPT.lower()
    for phrase in ("never ask for a customer id", "never calculate", "pending_approval",
                   "create_handoff", "search_help_docs", "never reveal", "order id and the item id",
                   "confirm"):
        assert phrase in text, phrase
