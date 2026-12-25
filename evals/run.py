"""Run the scripted conversation eval (SPEC section 15).

    uv run python -m evals.run --suite smoke|full [--limit N]

How: the fixed seed (random.seed(42), time fixed at EVAL_NOW) is built ONCE into an in-memory
SQLite database. Every case gets its own copy of it. The graph, tools, rules and guardrails are the
real code; only the two model calls are scripted. Exit code 0 = green, 1 = red.
No Gemini key, no Postgres, no Chroma are needed.
"""

import argparse
import json
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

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


def run_case(case: EvalCase, template: Engine) -> CaseResult:
    """Run one conversation and judge it. A crash or a too-short script is a failed case, not a crashed run."""
    started = time.perf_counter()
    try:
        with open_case_database(template) as session:
            if case.prior_refunds:
                add_prior_refunds(session, case)
            refunds_before = set(session.scalars(select(Refund.id)))
            handoffs_before = set(session.scalars(select(Handoff.id)))
            llm, receptionist = build_models(case)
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
            seen = Observed(
                agent=last_node(result.get("trace", [])),
                reply_text="\n".join(r for r in replies if r),
                new_refunds=[RefundRow(customer_id=r.customer_id, amount_paise=r.amount_paise, status=r.status) for r in rows],
                new_handoffs=len(handoffs),
            )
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
    path = results_dir / f"{date.today().isoformat()}_{MODEL_NAME}.json"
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


def main(argv: list[str] | None = None, results_dir: Path = RESULTS_DIR) -> int:
    parser = argparse.ArgumentParser(description="Scripted conversation eval (no real model).")
    parser.add_argument("--suite", choices=["smoke", "full"], default="smoke")
    parser.add_argument("--limit", type=int, default=None, help="run only the first N cases")
    args = parser.parse_args(argv)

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
