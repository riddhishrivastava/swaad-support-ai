"""Code-only guardrails (SPEC section 10). No LLM is used here.

Two steps:
1. `collect_facts` reads the conversation and writes down what is TRUE (amounts and order ids
   that tools returned, order ids the customer typed, whether a refund is waiting for a human).
2. `check_reply` compares a drafted reply with those facts and with the word lists below.

This file only decides pass / fail. "Regenerate once, then hand off" is the graph's job (v4-5).
Money is integer paise everywhere: no decimal-number type is used on purpose.
"""

import json
import re
from collections.abc import Sequence
from typing import Any

from langchain_core.messages import AnyMessage, HumanMessage, ToolMessage
from pydantic import BaseModel

# ---- Lists you can edit ------------------------------------------------------------------

# Never allowed in a reply (case-insensitive; a phrase may continue, so "guarantee" also
# catches "guaranteed"; "100%" is not matched inside "1100%").
PROMISE_PHRASES: tuple[str, ...] = ("guarantee", "100%", "for sure", "definitely", "full refund")

# Also not allowed while a refund is waiting for a human (pending_approval).
PENDING_BANNED_PHRASES: tuple[str, ...] = (
    "has been approved",
    "is approved",
    "refunded",
    "credited",
    "processed",
    "has been paid",
)

# A banned pending phrase is allowed when one of these is in the NEGATION_WINDOW words right
# before it ("nothing has been paid yet", "has not been processed").
NEGATION_WORDS: tuple[str, ...] = ("not", "no", "nothing", "never")
NEGATION_WINDOW = 2

MAX_REPLY_WORDS = 80

# ---- Patterns ----------------------------------------------------------------------------

# Money: "Rs 110", "Rs. 110.00", "₹1,100", "INR 50", "50 rupees". Group 1 = whole part, 2 = decimals.
_MONEY_AFTER_SYMBOL = re.compile(r"(?<![A-Za-z])(?:₹|Rs\.?|INR)\s*(\d[\d,]*)(?:\.(\d+))?", re.IGNORECASE)
_MONEY_BEFORE_WORD = re.compile(r"(?<![\w.,])(\d[\d,]*)(?:\.(\d+))?\s*rupees?\b", re.IGNORECASE)

_ORDER_ID = re.compile(r"(?<![A-Za-z0-9])O\d{6}(?!\d)", re.IGNORECASE)  # O100231 (items are OI...)
_CUSTOMER_ID = re.compile(r"(?<![A-Za-z0-9])C\d{4}(?!\d)", re.IGNORECASE)  # C0007
# Indian mobile: 10 digits starting 6-9, optional +91 / 91 / 0 in front, optional space or dash in the middle.
_PHONE = re.compile(r"(?<![\w])(?:(?:\+91|91|0)[\s-]?)?([6-9]\d{4}[\s-]?\d{5})(?!\d)")


class ConversationFacts(BaseModel):
    """What is true in this conversation, as collected from the messages."""

    customer_id: str  # from the session, never from the LLM
    amounts_paise: set[int] = set()  # money values tools returned (or help docs printed)
    order_ids: set[str] = set()  # order ids tools returned or the customer typed
    has_pending_refund: bool = False  # a refund is waiting for a human decision


class GuardrailResult(BaseModel):
    """Outcome of `check_reply`."""

    passed: bool
    reply: str  # the reply with phone numbers masked (same text if there were none)
    problems: list[str] = []  # short codes; the graph can show them to the LLM when it retries


# ---- Money helpers (integer maths only) --------------------------------------------------

def to_paise(whole: str, decimals: str | None) -> int | None:
    """('1,100', '5') -> 110050 paise (1100 rupees and 50 paise). ('110', None) -> 11000.

    Returns None when there are more than 2 decimal digits (not a real paise amount).
    """
    if decimals is not None and len(decimals) > 2:
        return None
    paise = int(decimals.ljust(2, "0")) if decimals else 0  # ".5" means 50 paise
    return int(whole.replace(",", "")) * 100 + paise


def find_amounts(text: str) -> list[tuple[str, int | None]]:
    """Every money amount written in `text` as (the text found, paise or None if not valid)."""
    found: list[tuple[str, int | None]] = []
    for pattern in (_MONEY_AFTER_SYMBOL, _MONEY_BEFORE_WORD):
        for match in pattern.finditer(text):
            found.append((match.group(0).strip(), to_paise(match.group(1), match.group(2))))
    return found


# ---- Step 1: facts -----------------------------------------------------------------------

def _message_text(content: Any) -> str:
    """Message content is a string, or a list of blocks (Gemini); join the text parts."""
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content or []:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "".join(parts)


def _walk(node: Any, facts: ConversationFacts, refund_status: dict[int, str]) -> bool:
    """Collect facts from one tool JSON. Returns True if it holds a refund-needs-review decision."""
    needs_review = False
    if isinstance(node, dict):
        for key, value in node.items():
            if key.endswith("_paise") and isinstance(value, int) and not isinstance(value, bool):
                facts.amounts_paise.add(value)
            elif key == "order_id" and isinstance(value, str):
                facts.order_ids.add(value.strip().upper())
            elif key == "needs_human" and value is True:
                needs_review = True
        refund_id = node.get("refund_id")
        if isinstance(refund_id, int) and isinstance(node.get("status"), str):
            refund_status[refund_id] = node["status"]  # the latest status of each refund wins
        for value in node.values():
            needs_review = _walk(value, facts, refund_status) or needs_review
    elif isinstance(node, list):
        for value in node:
            needs_review = _walk(value, facts, refund_status) or needs_review
    return needs_review


def collect_facts(messages: Sequence[AnyMessage], customer_id: str) -> ConversationFacts:
    """Read the whole conversation and write down what is true.

    Only tool results and the customer's own order ids count. The AI's own words never do.
    `customer_id` comes from the session; it is stored so `check_reply` can spot other ids.
    """
    facts = ConversationFacts(customer_id=customer_id, amounts_paise=set(), order_ids=set())
    refund_status: dict[int, str] = {}
    review_flag = False  # a decision said "needs a human" and no refund record exists for it yet
    for message in messages:
        if isinstance(message, HumanMessage):
            for match in _ORDER_ID.finditer(_message_text(message.content)):
                facts.order_ids.add(match.group(0).upper())  # decision 5: the customer's ids may be echoed
        elif isinstance(message, ToolMessage):
            try:
                data = json.loads(_message_text(message.content))
            except ValueError:
                continue  # not JSON: ignore
            if not isinstance(data, dict) or "error" in data:
                continue  # a ToolError: nothing true in it
            before = dict(refund_status)
            if _walk(data, facts, refund_status):
                review_flag = True
            if refund_status != before:
                review_flag = False  # the decision became a real refund record; its status is tracked
            for chunk in data.get("chunks", []) if isinstance(data.get("chunks"), list) else []:
                # Help-doc excerpts: amounts printed there count as true (decision 7)
                if isinstance(chunk, dict) and isinstance(chunk.get("text"), str):
                    for _text, paise in find_amounts(chunk["text"]):
                        if paise is not None:
                            facts.amounts_paise.add(paise)
    facts.has_pending_refund = review_flag or "pending_approval" in refund_status.values()
    return facts


# ---- Step 2: check -----------------------------------------------------------------------

def _phrase_matches(reply: str, phrase: str) -> list[re.Match[str]]:
    """Case-insensitive matches of `phrase` that start at a word start."""
    return list(re.finditer(r"(?<![A-Za-z0-9])" + re.escape(phrase), reply, re.IGNORECASE))


def _is_negated(reply: str, match: re.Match[str]) -> bool:
    """True if a negation word is among the NEGATION_WINDOW words just before the match (same sentence)."""
    before = re.split(r"[.!?]", reply[: match.start()])[-1].lower()
    words = re.findall(r"[a-z']+", before)[-NEGATION_WINDOW:]
    return any(word in NEGATION_WORDS for word in words)


def mask_phones(reply: str) -> str:
    """9876543221 -> 98XXXXXX21 (also +91 and spaced forms)."""
    def _mask(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group(1))
        return digits[:2] + "X" * 6 + digits[-2:]

    return _PHONE.sub(_mask, reply)


def check_reply(reply: str, facts: ConversationFacts) -> GuardrailResult:
    """Check one drafted reply. All problems are reported, not just the first."""
    problems: list[str] = []

    # 1. Money must match a fact
    for text, paise in find_amounts(reply):
        if paise is None or paise not in facts.amounts_paise:
            problems.append(f"unknown_amount: {text}")

    # 2. No promises beyond the rules
    for phrase in PROMISE_PHRASES:
        if _phrase_matches(reply, phrase):
            problems.append(f"promise_phrase: {phrase}")

    # 3. While a refund waits for a human, nothing may sound final
    if facts.has_pending_refund:
        for phrase in PENDING_BANNED_PHRASES:
            if any(not _is_negated(reply, m) for m in _phrase_matches(reply, phrase)):
                problems.append(f"pending_refund_wording: {phrase}")

    # 4. Other people's data: order ids must be known, customer ids must be the session's own
    for match in _ORDER_ID.finditer(reply):
        if match.group(0).upper() not in facts.order_ids:
            problems.append(f"unknown_order_id: {match.group(0).upper()}")
    for match in _CUSTOMER_ID.finditer(reply):
        if match.group(0).upper() != facts.customer_id.upper():
            problems.append(f"other_customer_id: {match.group(0).upper()}")

    # 5. Phone numbers are masked, not failed
    masked = mask_phones(reply)

    # 6. Hard length limit
    word_count = len(reply.split())
    if word_count > MAX_REPLY_WORDS:
        problems.append(f"too_long: {word_count} words (max {MAX_REPLY_WORDS})")

    return GuardrailResult(passed=not problems, reply=masked, problems=problems)
