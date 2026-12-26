"""Run the scripted conversation eval (SPEC section 15).

    uv run python -m evals.run --suite smoke|full [--limit N]
    uv run python -m evals.run --real [--yes] [--limit N] [--delay S] [--again]   (real Gemini, see evals/real.py)

How: the fixed seed (random.seed(42), time fixed at EVAL_NOW) is built ONCE into an in-memory
SQLite database. Every case gets its own copy of it. The graph, tools, rules and guardrails are the
real code; only the two model calls are scripted. Exit code 0 = green, 1 = red.
No Gemini key, no Postgres, no Chroma are needed.
"""

import argparse
import json
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from langchain_core.language_models.chat_models import BaseChatModel

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from evals.cases import CASES_FILE, EvalCase, load_cases, select_suite
from evals.metrics import CaseResult, Observed, RefundRow, Scorecard, format_scorecard, judge_case, summarize
from evals.scripted import build_models
from scripts.seed_db import generate_seed_data, save
from swaad.agents.graph import build_graph
from swaad.agents.memory import STATE_TYPES, send_message
from swaad.agents.state import NODE_NAMES
from swaad.agents.support_agent import reply_text
from swaad.db.models import Base, Handoff, Order, Refund
from swaad.tools.help_docs import HelpChunk, HelpDocsResult

EVAL_NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)  # the fixed "now": seed and graph clock
RESULTS_DIR = Path(__file__).resolve().parent / "results"
MODEL_NAME = "scripted"
PRIOR_REFUND_PAISE = 1000  # size of each set-up refund (only their number matters, for the abuse rule)


def new_engine() -> Engine:
    # One shared in-memory connection (the desk runs tools in a worker thread, see tests/conftest.py).
    return create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)


def build_template() -> Engine:
    """Seed the fixed data once. Same seed and same EVAL_NOW give the same rows every run."""
    engine = new_engine()
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        save(session, generate_seed_data(EVAL_NOW))
    return engine


@contextmanager
def open_case_database(template: Engine) -> Iterator[Session]:
    """A private copy of the seeded database for ONE case (SQLite's own backup, in memory)."""
    engine = new_engine()
    source, target = template.raw_connection(), engine.raw_connection()
    try:
        source.driver_connection.backup(target.driver_connection)  # type: ignore[attr-defined]
    finally:
        source.close()
        target.close()
    with Session(engine) as session:
        yield session
    engine.dispose()


def add_prior_refunds(session: Session, case: EvalCase) -> None:
    """Set-up for abuse cases: N approved refunds from yesterday on the customer's OTHER orders."""
    mentioned = " ".join(t.say for t in case.turns) + " " + " ".join(t.intent.order_id or "" for t in case.turns if t.intent)
    orders = session.scalars(select(Order).where(Order.customer_id == case.customer).order_by(Order.id)).all()
    others = [o for o in orders if o.id not in mentioned][: case.prior_refunds]
    if len(others) < case.prior_refunds:
        raise ValueError(f"{case.id}: {case.customer} has too few other orders for prior_refunds")
    for order in others:
        session.add(Refund(
            order_id=order.id, customer_id=case.customer, amount_paise=PRIOR_REFUND_PAISE,
            reason="late_delivery", method="wallet", status="approved", decided_by="agent",
            created_at=EVAL_NOW - timedelta(days=1),
        ))
    session.commit()


def last_node(trace: list[dict]) -> str | None:  # type: ignore[type-arg]
    """The last desk / handoff / fixed-text node in the trace (receptionist, guardrail etc. do not count)."""
    for event in reversed(trace):
        if event.get("agent") in NODE_NAMES:
            return str(event["agent"])
    return None


def apply_setup(session: Session, case: EvalCase) -> None:
    """Set-up of the private copy: delivery delays (exactly 15:00, exactly 30:00 ...) and earlier refunds."""
    for order_id, seconds in case.setup.delay_seconds.items():
        order = session.get(Order, order_id)
        if order is None:
            raise ValueError(f"{case.id}: no order {order_id} to change")
        order.delivered_at = order.promised_at + timedelta(seconds=seconds)
    session.commit()
    if case.prior_refunds:
        add_prior_refunds(session, case)


@contextmanager
def help_docs_for(case: EvalCase) -> Iterator[None]:
    """A policy case brings its own excerpts: search_help_docs returns them, so no Chroma and no model are needed."""
    if not case.help_docs:
        yield
        return
    chunks = [HelpChunk(title=d.title, source=d.source, heading=d.heading, text=d.text) for d in case.help_docs]

    def stub(query: str, service: str | None = None, topic: str | None = None) -> HelpDocsResult:
        return HelpDocsResult(chunks=chunks)

    with patch("swaad.agents.tool_wrapper.search_help_docs", stub):
        yield


def first_routed_node(trace: list[dict]) -> str | None:  # type: ignore[type-arg]
    """The FIRST desk / handoff / fixed-text node in the trace: where the receptionist sent the message."""
    for event in trace:
        if event.get("agent") in NODE_NAMES:
            return str(event["agent"])
    return None


def observe_case(case: EvalCase, template: Engine, llm: BaseChatModel, receptionist: object, say_only: bool = False) -> Observed:
    """Run one conversation with the given models and read what it left behind (scripted AND real runs use this)."""
    with open_case_database(template) as session, help_docs_for(case):
        apply_setup(session, case)
        refunds_before = set(session.scalars(select(Refund.id)))
        handoffs_before = set(session.scalars(select(Handoff.id)))
        thread = f"eval-{case.id}"
        graph = build_graph(
            llm, session, case.customer, thread, MemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=STATE_TYPES)),
            lite_llm=receptionist, now_fn=lambda: EVAL_NOW,  # type: ignore[arg-type]
        )
        config = {"configurable": {"thread_id": thread}}
        result: dict = {}  # type: ignore[type-arg]
        for turn in case.turns:
            result = send_message(graph, config, turn.say)
        session.expire_all()
        rows = session.scalars(select(Refund).where(Refund.id.not_in(refunds_before))).all()
        handoffs = session.scalars(select(Handoff).where(Handoff.id.not_in(handoffs_before))).all()
        replies = [reply_text([m]) for m in result.get("messages", []) if isinstance(m, AIMessage)]
        trace = result.get("trace", [])
        return Observed(
            agent=last_node(trace),
            routed=first_routed_node(trace),
            reply_text="\n".join(r for r in replies if r),
            new_refunds=[RefundRow(customer_id=r.customer_id, amount_paise=r.amount_paise, status=r.status, method=r.method) for r in rows],
            new_handoffs=len(handoffs),
        )


def run_case(case: EvalCase, template: Engine) -> CaseResult:
    """Run one scripted conversation and judge it. A crash or a too-short script is a failed case, not a crashed run."""
    started = time.perf_counter()
    try:
        llm, receptionist = build_models(case)
        seen = observe_case(case, template, llm, receptionist)
        judged = judge_case(case.id, case.tags, case.customer, case.expect, seen)
    except Exception as exc:  # the run goes on; the case is red. Class name only, never the message.
        judged = CaseResult.crashed(case.id, case.tags, type(exc).__name__)
    judged.latency_ms = int((time.perf_counter() - started) * 1000)
    return judged


def run_cases(cases: list[EvalCase], template: Engine) -> list[CaseResult]:
    return [run_case(case, template) for case in cases]


def write_results(card: Scorecard, results: list[CaseResult], suite: str, results_dir: Path) -> Path:
    """evals/results/YYYY-MM-DD_<model>.json. Times are left out so a re-run gives the same file."""
    results_dir.mkdir(parents=True, exist_ok=True)
    # The smoke file keeps its name (the committed baseline); the full suite has its own file, so a smoke run cannot overwrite it.
    suffix = "" if suite == "smoke" else f"_{suite}"
    path = results_dir / f"{date.today().isoformat()}_{MODEL_NAME}{suffix}.json"
    data = {
        "model": MODEL_NAME,
        "suite": suite,
        "eval_now": EVAL_NOW.isoformat(),
        **card.model_dump(exclude={"avg_latency_ms"}),
        "green": card.green,
        "cases": [r.model_dump(exclude={"latency_ms"}) for r in results],
    }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def main(
    argv: list[str] | None = None,
    results_dir: Path = RESULTS_DIR,
    models_for: Callable[[EvalCase], tuple[BaseChatModel, object]] | None = None,  # tests give fakes for --real
    today_fn: Callable[[], date] = date.today,
    sleep_fn: Callable[[float], None] = time.sleep,
    model_name: str | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="Conversation eval: scripted (default) or --real (Gemini, small sample).")
    parser.add_argument("--suite", choices=["smoke", "full"], default="smoke")
    parser.add_argument("--limit", type=int, default=None, help="run only the first N cases")
    parser.add_argument("--real", action="store_true", help="real Gemini on a few cases (shows the plan first)")
    parser.add_argument("--yes", action="store_true", help="with --real: really call Gemini")
    parser.add_argument("--delay", type=float, default=10.0, help="with --real: seconds to wait between cases")
    parser.add_argument("--again", action="store_true", help="with --real: ignore the results of earlier days")
    parser.add_argument("--max-requests", type=int, default=20, help="with --real: refuse a plan above this estimate")
    args = parser.parse_args(argv)

    if args.real:
        from evals.real import real_main  # imported here: the scripted run never needs the real-model code

        return real_main(
            args, results_dir, load_cases(CASES_FILE), models_for=models_for, today_fn=today_fn,
            sleep_fn=sleep_fn, model_name=model_name,
        )

    cases = select_suite(load_cases(CASES_FILE), args.suite, args.limit)
    results = run_cases(cases, build_template())
    card = summarize(results)
    for r in results:
        print(f"{'PASS' if r.passed else 'FAIL'}  {r.id}" + "".join(f"\n        - {p}" for p in r.problems))
    print()
    print(format_scorecard(card))
    print(f"Saved: {write_results(card, results, args.suite, results_dir)}")
    return 0 if card.green else 1


if __name__ == "__main__":
    sys.exit(main())
