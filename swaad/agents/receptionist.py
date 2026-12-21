"""The receptionist (SPEC section 8): reads a message, returns an `Intent`, and `route()` picks the node.

`classify_message` and `route` are "TODO for me": the user writes their bodies (v4-2).
"""

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from swaad.agents.state import Intent

# The receptionist only sees this many of the latest messages.
RECENT_MESSAGE_COUNT = 4


def recent_messages(messages: list[Any], n: int = RECENT_MESSAGE_COUNT) -> list[Any]:
    """The last `n` messages (all of them if there are fewer). Does not change the list."""
    if n <= 0:
        return []
    return list(messages[-n:])


def classify_message(
    llm: BaseChatModel, messages: list[Any], active_agent: str | None
) -> Intent:
    """Read the latest customer message and return an `Intent`.

    Input: the chat model (the "lite" one), the conversation so far, and the name of the
    specialist already in the middle of a conversation (or None). The receptionist must look
    only at `recent_messages(messages)` plus `active_agent`, so that a short reply such as
    "yes" continues with the active agent instead of being read as small talk.
    Output: an `Intent` (structured output). `order_id` is only a hint.
    """
    raise NotImplementedError("TODO: classify_message")


def route(intent: Intent) -> str:
    """Map an `Intent` to the next node name (one of `swaad.agents.state.NODE_NAMES`).

    SPEC section 8:
      order_status, cancel                                     -> order_agent
      refund                                                   -> refund_agent
      policy_question                                          -> policy_agent
      complaint_quality, human_request, sentiment == "abusive" -> handoff
      small_talk                                               -> respond_directly
      out_of_scope                                             -> refuse
    An abusive sentiment wins over the category.
    """
    raise NotImplementedError("TODO: route")
