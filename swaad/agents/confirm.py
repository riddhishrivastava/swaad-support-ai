"""The customer's "yes" before a cancel, decided by code (v4-6). Written by Claude Code.

The question is a fixed text and the answer is read with a strict word list. The AI never
sees the word list and never produces the answer: it only receives "confirmed" or "declined".
"""

# Edit this list to change what counts as a yes. Everything else counts as NO (the safe side).
YES_WORDS: frozenset[str] = frozenset(
    {"yes", "y", "yeah", "yep", "ok", "okay", "sure", "confirm", "yes please", "haan"}
)

# Fixed question. No amount in it (decision v4-6).
CANCEL_QUESTION = "Cancel order {order_id}? Reply yes or no."


def is_yes(text: str) -> bool:
    """True only if the whole message is one of YES_WORDS (case, spaces and . ! at the end ignored)."""
    cleaned = " ".join(text.strip().lower().rstrip(".! ").split())
    return cleaned in YES_WORDS
