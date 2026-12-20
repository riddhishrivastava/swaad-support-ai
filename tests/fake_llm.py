"""A fake chat model for tests: it replays a script of replies. No network, no Gemini."""

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult


def tool_call(name: str, **args: Any) -> AIMessage:
    """A scripted reply in which the model asks for one tool."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call_{name}"}])


class ScriptedChatModel(BaseChatModel):
    """Returns the scripted messages one by one. `seen` keeps every message list it was given."""

    script: list[AIMessage]
    seen: list[list[BaseMessage]] = []
    position: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-fake"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedChatModel":
        return self  # the fake ignores the tool schemas; it only replays the script

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        self.seen.append(list(messages))
        reply = self.script[self.position]
        self.position += 1
        return ChatResult(generations=[ChatGeneration(message=reply)])
