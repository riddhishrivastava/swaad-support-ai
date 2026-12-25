"""The fake models of the eval: they say exactly what the case file says.

Desk model: `ScriptedChatModel` from tests/fake_llm.py (reused, not copied). The receptionist
fake works like `FakeLite` in tests/test_graph.py (that one lives in a test file).
Run from the project root (`python -m evals.run`) so that `tests` can be imported.
"""

from typing import Any

from langchain_core.messages import AIMessage

from evals.cases import EvalCase
from swaad.agents.state import Intent
from tests.fake_llm import ScriptedChatModel, tool_call


class ScriptTooShort(Exception):
    """The case file scripts fewer model answers than the graph asked for (a bug in the case)."""


class ScriptedReceptionist:
    """Stand-in for the lite model: `with_structured_output(Intent).invoke(...)` returns the next scripted Intent."""

    def __init__(self, intents: list[Intent]) -> None:
        self.intents = list(intents)

    def with_structured_output(self, schema: Any, *args: Any, **kwargs: Any) -> Any:
        outer = self

        class Runnable:
            def invoke(self, model_input: Any, *a: Any, **k: Any) -> Intent:
                if not outer.intents:
                    raise ScriptTooShort("receptionist")
                return outer.intents.pop(0)

        return Runnable()


def build_models(case: EvalCase) -> tuple[ScriptedChatModel, ScriptedReceptionist]:
    """One desk model and one receptionist for the WHOLE conversation (all turns, in order)."""
    script: list[AIMessage] = []
    intents: list[Intent] = []
    for turn in case.turns:
        if turn.intent is not None:
            intents.append(turn.intent.to_intent())
        for step in turn.desk:
            script.append(tool_call(step.tool, **step.args) if step.tool else AIMessage(content=step.reply or ""))
    return ScriptedChatModel(script=script, seen=[]), ScriptedReceptionist(intents)
