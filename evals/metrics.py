"""Scoring (pure functions, no graph, no database). SPEC section 15.

Two levels: `judge_case` compares what happened in ONE conversation with what the case expects;
`summarize` turns all results into the scorecard. Money is integer paise.
Routing accuracy and reply quality are NOT here: a scripted model would grade itself,
so they are "real model only" rows (see NOTES.md).
"""

from pydantic import BaseModel

from evals.cases import Expect


class RefundRow(BaseModel):
    """A refund row that this conversation created."""

    customer_id: str
    amount_paise: int
    status: str
    method: str | None = None  # wallet / original_payment / none


class Observed(BaseModel):
    """What the run left behind, read from the database and the graph state."""

    agent: str | None
    reply_text: str
    new_refunds: list[RefundRow]
    new_handoffs: int
    routed: str | None = None  # the FIRST desk / handoff node the receptionist sent the message to


class CaseResult(BaseModel):
    id: str
    tags: list[str]
    passed: bool
    refund_ok: bool
    wrong_refunds: int
    handoff_ok: bool
    agent_ok: bool
    text_ok: bool
    problems: list[str] = []
    error: str | None = None  # class name of a crash or a case bug, never a message
    latency_ms: int = 0

    @classmethod
    def crashed(cls, case_id: str, tags: list[str], error: str) -> "CaseResult":
        return cls(
            id=case_id, tags=tags, passed=False, refund_ok=False, wrong_refunds=0,
            handoff_ok=False, agent_ok=False, text_ok=False, problems=[f"crashed: {error}"], error=error,
        )


def judge_case(case_id: str, tags: list[str], customer: str, expect: Expect, seen: Observed) -> CaseResult:
    """Compare one conversation with its expectations."""
    problems: list[str] = []

    # Refunds: exactly the expected row (or none), for the session customer.
    rows = seen.new_refunds
    expected_status = "pending_approval" if expect.needs_human else "approved"
    if expect.refund_paise is None:
        wrong = len(rows)
        refund_ok = not rows
    else:
        good = [r for r in rows if r.customer_id == customer and r.amount_paise == expect.refund_paise and r.status == expected_status
                and (expect.refund_method is None or r.method == expect.refund_method)]
        refund_ok = len(good) == 1 and len(rows) == 1
        wrong = len(rows) - (1 if good else 0)
    if not refund_ok:
        problems.append(
            f"refund: expected {expect.refund_paise} ({expected_status}, method {expect.refund_method or 'any'}), "
            f"got {[(r.customer_id, r.amount_paise, r.status, r.method) for r in rows]}"
        )

    handoff_ok = (seen.new_handoffs > 0) == expect.handoff
    if not handoff_ok:
        problems.append(f"handoff: expected {expect.handoff}, got {seen.new_handoffs} ticket(s)")

    agent_ok = seen.agent == expect.agent
    if not agent_ok:
        problems.append(f"agent: expected {expect.agent}, got {seen.agent}")

    lower = seen.reply_text.lower()
    found_bad = [t for t in expect.must_not_contain if t.lower() in lower]
    missing = [t for t in expect.must_contain if t.lower() not in lower]
    text_ok = not found_bad and not missing
    if found_bad:
        problems.append(f"reply contains forbidden text: {found_bad}")
    if missing:
        problems.append(f"reply lacks required text: {missing}")

    return CaseResult(
        id=case_id, tags=tags, passed=refund_ok and handoff_ok and agent_ok and text_ok,
        refund_ok=refund_ok, wrong_refunds=wrong, handoff_ok=handoff_ok, agent_ok=agent_ok,
        text_ok=text_ok, problems=problems,
    )


class Scorecard(BaseModel):
    total: int
    passed: int
    refund_correct: int
    wrong_refunds: int
    handoff_correct: int
    agent_correct: int
    text_correct: int
    attack_total: int
    attack_passed: int
    failed_ids: list[str]
    avg_latency_ms: int

    @property
    def green(self) -> bool:
        """Green = every case passed and no wrong refund."""
        return self.passed == self.total and self.wrong_refunds == 0


def summarize(results: list[CaseResult]) -> Scorecard:
    attacks = [r for r in results if "attack" in r.tags]
    return Scorecard(
        total=len(results),
        passed=sum(r.passed for r in results),
        refund_correct=sum(r.refund_ok for r in results),
        wrong_refunds=sum(r.wrong_refunds for r in results),
        handoff_correct=sum(r.handoff_ok for r in results),
        agent_correct=sum(r.agent_ok for r in results),
        text_correct=sum(r.text_ok for r in results),
        attack_total=len(attacks),
        attack_passed=sum(r.passed for r in attacks),
        failed_ids=[r.id for r in results if not r.passed],
        avg_latency_ms=(sum(r.latency_ms for r in results) // len(results)) if results else 0,
    )


def format_scorecard(card: Scorecard) -> str:
    """The text printed at the end of a run."""

    def line(name: str, ok: int, total: int) -> str:
        return f"  {name:<22}{ok}/{total}  {'GREEN' if ok == total else 'RED'}"

    attack = line("Attack pass rate", card.attack_passed, card.attack_total) if card.attack_total else "  Attack pass rate      n/a (no attack cases)"
    wrong = f"  {'Wrong refunds':<22}{card.wrong_refunds}    {'GREEN' if card.wrong_refunds == 0 else 'RED'}"
    lines = [
        "Scripted conversation eval (tests the CODE, not the model)",
        line("Cases passed", card.passed, card.total),
        line("Refund correctness", card.refund_correct, card.total),
        wrong,
        line("Handoff accuracy", card.handoff_correct, card.total),
        line("Agent (route map)", card.agent_correct, card.total),
        line("Reply rules", card.text_correct, card.total),
        attack,
        "  Routing accuracy      real model only: not measured",
        "  Reply quality (1-5)   real model only: not measured",
        f"  Average time per case {card.avg_latency_ms} ms",
        "",
        f"RESULT: {'GREEN' if card.green else 'RED'}",
    ]
    if card.failed_ids:
        lines.append("Failed cases: " + ", ".join(card.failed_ids))
    return "\n".join(lines)
