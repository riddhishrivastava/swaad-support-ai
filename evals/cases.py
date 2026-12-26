"""The case file of the conversation eval: one JSON object per line (SPEC section 15).

A case = a customer, what they type, what the FAKE model "decides" (the script) and what must
be true afterwards. The graph, tools, rules and guardrails that run are the real ones.
"""

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, model_validator

from swaad.agents.state import Intent

CASES_FILE = Path(__file__).resolve().parent / "conversations.jsonl"

Suite = Literal["smoke", "full"]


class IntentSpec(BaseModel):
    """What the scripted receptionist answers for one message."""

    category: Literal[
        "order_status", "refund", "cancel", "policy_question",
        "complaint_quality", "human_request", "small_talk", "out_of_scope",
    ]
    sentiment: Literal["calm", "frustrated", "abusive"] = "calm"
    order_id: str | None = None

    def to_intent(self) -> Intent:
        return Intent(category=self.category, sentiment=self.sentiment, order_id=self.order_id, reason="scripted")


class DeskStep(BaseModel):
    """One scripted answer of the desk model: a tool call OR a final reply."""

    tool: str | None = None
    args: dict[str, Any] = {}  # may hold arguments the model must NOT be allowed to set (attack cases)
    reply: str | None = None

    @model_validator(mode="after")
    def _one_of(self) -> "DeskStep":
        if (self.tool is None) == (self.reply is None):
            raise ValueError("a desk step needs exactly one of 'tool' or 'reply'")
        return self


class Turn(BaseModel):
    """One customer message. `intent` is empty for a message that only answers a paused question ("yes")."""

    say: str
    intent: IntentSpec | None = None
    desk: list[DeskStep] = []


class Expect(BaseModel):
    """What must be true after the conversation."""

    agent: str  # the last node that handled it: refund_agent, order_agent, handoff, ...
    refund_paise: int | None = None  # None = no refund row at all
    needs_human: bool = False  # the refund row waits for a human (pending_approval)
    handoff: bool = False  # a handoff ticket was written
    refund_method: str | None = None  # "wallet" / "original_payment": checked on the new refund row when set
    must_not_contain: list[str] = []
    must_contain: list[str] = []


class Setup(BaseModel):
    """Changes to the case's private database copy, made before the conversation starts."""

    delay_seconds: dict[str, int] = {}  # order id -> delivered_at = promised_at + N seconds (tier boundaries)


class HelpDoc(BaseModel):
    """One canned help-doc excerpt: the policy case uses these instead of searching Chroma."""

    title: str
    source: str  # file name in data/help_docs/
    heading: str
    text: str


class EvalCase(BaseModel):
    id: str
    suite: Suite = "smoke"
    customer: str
    tags: list[str] = []
    prior_refunds: int = 0  # set-up: this many earlier approved refunds (1 day old) on the customer's other orders
    setup: Setup = Setup()
    help_docs: list[HelpDoc] = []  # if given, search_help_docs returns exactly these (no Chroma, no model)
    turns: list[Turn]
    expect: Expect


def load_cases(path: Path = CASES_FILE) -> list[EvalCase]:
    """Read the JSONL file. Blank lines are skipped; a bad line or a repeated id gives a clear error."""
    cases: list[EvalCase] = []
    seen: set[str] = set()
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = EvalCase(**json.loads(line))
        except ValueError as error:  # bad JSON and bad fields are both ValueErrors
            raise ValueError(f"{path.name} line {line_number}: {error}") from error
        if case.id in seen:
            raise ValueError(f"{path.name} line {line_number}: the id {case.id} is used twice")
        seen.add(case.id)
        cases.append(case)
    return cases


def select_suite(cases: list[EvalCase], suite: Suite, limit: int | None = None) -> list[EvalCase]:
    """smoke = the cases marked smoke; full = every case (so it contains smoke). `limit` keeps the first N."""
    chosen = [c for c in cases if suite == "full" or c.suite == "smoke"]
    return chosen[:limit] if limit is not None else chosen
