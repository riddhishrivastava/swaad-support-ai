"""Tests for create_handoff (in-memory SQLite, no Gemini)."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from swaad.db.models import Handoff
from swaad.tools.common import ToolError
from swaad.tools.handoff import (
    MAX_REASON_CHARS,
    MAX_SUMMARY_CHARS,
    HandoffResult,
    create_handoff,
)
from tests.conftest import NOW


def count_handoffs(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Handoff))


def test_handoff_row_is_written_from_session_values(db_session: Session) -> None:
    result = create_handoff(db_session, "C0007", "thread-1", "  Quality complaint ", " Food was cold. ", now=NOW)
    assert isinstance(result, HandoffResult)
    row = db_session.get(Handoff, result.handoff_id)
    assert (row.thread_id, row.customer_id, row.status) == ("thread-1", "C0007", "open")
    assert row.order_id is None
    assert (row.reason, row.summary) == ("Quality complaint", "Food was cold.")  # trimmed
    assert row.created_at.replace(tzinfo=None) == NOW.replace(tzinfo=None)


def test_second_call_in_same_thread_reuses_the_open_handoff(db_session: Session) -> None:
    first = create_handoff(db_session, "C0007", "thread-1", "r", "s", now=NOW)
    second = create_handoff(db_session, "C0007", "thread-1", "another r", "another s", now=NOW)
    assert second.handoff_id == first.handoff_id
    assert count_handoffs(db_session) == 1


def test_resolved_handoff_does_not_block_a_new_one(db_session: Session) -> None:
    first = create_handoff(db_session, "C0007", "thread-1", "r", "s", now=NOW)
    db_session.get(Handoff, first.handoff_id).status = "resolved"
    db_session.flush()
    second = create_handoff(db_session, "C0007", "thread-1", "r", "s", now=NOW)
    assert second.handoff_id != first.handoff_id


def test_different_thread_gets_a_new_row(db_session: Session) -> None:
    a = create_handoff(db_session, "C0007", "thread-1", "r", "s", now=NOW)
    b = create_handoff(db_session, "C0007", "thread-2", "r", "s", now=NOW)
    assert a.handoff_id != b.handoff_id and count_handoffs(db_session) == 2


def test_same_thread_id_for_another_customer_is_not_reused(db_session: Session) -> None:
    a = create_handoff(db_session, "C0007", "thread-1", "r", "s", now=NOW)
    b = create_handoff(db_session, "C0008", "thread-1", "r", "s", now=NOW)
    assert a.handoff_id != b.handoff_id


def test_blank_text_is_an_error_and_writes_nothing(db_session: Session) -> None:
    assert isinstance(create_handoff(db_session, "C0007", "t", "   ", "summary", now=NOW), ToolError)
    assert isinstance(create_handoff(db_session, "C0007", "t", "reason", "", now=NOW), ToolError)
    assert count_handoffs(db_session) == 0


def test_too_long_text_is_an_error_and_writes_nothing(db_session: Session) -> None:
    long_reason = create_handoff(db_session, "C0007", "t", "x" * (MAX_REASON_CHARS + 1), "s", now=NOW)
    long_summary = create_handoff(db_session, "C0007", "t", "r", "x" * (MAX_SUMMARY_CHARS + 1), now=NOW)
    assert isinstance(long_reason, ToolError) and isinstance(long_summary, ToolError)
    assert count_handoffs(db_session) == 0
    # exactly at the limit is fine
    assert isinstance(
        create_handoff(db_session, "C0007", "t", "x" * MAX_REASON_CHARS, "y" * MAX_SUMMARY_CHARS, now=NOW),
        HandoffResult,
    )


def test_handoff_does_not_commit_the_caller_does(db_session: Session) -> None:
    result = create_handoff(db_session, "C0007", "thread-1", "r", "s", now=NOW)
    db_session.rollback()
    assert db_session.get(Handoff, result.handoff_id) is None
