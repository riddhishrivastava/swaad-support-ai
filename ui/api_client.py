"""The UI's only door to the backend: it calls the HTTP API (SPEC section 12) and nothing else.

Plain Python, no Streamlit, so it is tested with FastAPI's TestClient (tests/test_ui_client.py).
It does NOT import the graph, the database or the models: `streamlit run` should load only light
modules. The request/answer shapes that are light come from `swaad.api.schemas`; the two that live
in heavy modules (`PendingItem`, `DecisionResult`) have small copies here, and a test checks that
their fields match the backend.
"""

from datetime import datetime
from typing import Any, Literal, TypeVar

import httpx
from pydantic import BaseModel, StringConstraints, TypeAdapter, ValidationError

from swaad.api.schemas import ChatResponse, CustomerItem, HandoffItem, ThreadResponse, ThreadSummary
from ui.content import CUSTOMER_BUSY_TEXT, CUSTOMER_ERROR_TEXT, ERROR_TEXTS

API_URL = "http://127.0.0.1:8000"  # where `uvicorn swaad.api.main:app` listens (not a secret)
READ_TIMEOUT = 10.0  # seconds, for the plain reads
CHAT_TIMEOUT = 200.0  # one model call can wait up to 180 s (swaad/llm.py)
MAX_MESSAGE_CHARS = 1000  # same limit as the API (MessageText)

T = TypeVar("T")


class PendingItem(BaseModel):
    """One refund waiting for a person (copy of swaad.approvals.PendingApproval)."""

    refund_id: int
    customer_id: str
    order_id: str
    amount_paise: int
    reason: str
    method: str
    thread_id: str | None = None


class DecisionResult(BaseModel):
    """What the API says after a decision (copy of swaad.agents.approval_flow.DecisionOutcome)."""

    refund_id: int
    status: Literal["approved", "rejected"]
    amount_paise: int
    method: str
    thread_id: str | None
    resumed: bool
    notice: str | None


class ApiError(Exception):
    """A failed call, with a sentence that is safe and plain enough to show as it is.
    `status` is the HTTP status, or None when there was no answer at all."""

    def __init__(self, status: int | None, text: str) -> None:
        super().__init__(text)
        self.status = status
        self.text = text


def rupees(paise: int) -> str:
    """Integer paise to text, e.g. 11000 -> 'Rs 110.00'. Money is never a float."""
    if isinstance(paise, bool) or not isinstance(paise, int):
        raise TypeError("paise must be an int")
    sign = "-" if paise < 0 else ""
    whole, part = divmod(abs(paise), 100)
    return f"{sign}Rs {whole}.{part:02d}"


def customer_label(customer: CustomerItem) -> str:
    """The text in the dropdown: id, name, city and (if so) Premium."""
    label = f"{customer.customer_id} · {customer.name} · {customer.city}"
    return f"{label} · Premium" if customer.is_premium else label


def message_problem(text: str) -> str | None:
    """None when the message is fine; otherwise the sentence to show. Same rule as the API (1 to 1000 after trimming)."""
    if 1 <= len(text.strip()) <= MAX_MESSAGE_CHARS:
        return None
    return ERROR_TEXTS["bad_message"]


def error_text_for(exc: ApiError, developer_view: bool) -> str:
    """The sentence to show for a failed call. Developer view: the real text. Customer view: one plain
    sentence (a busy chat has its own); the "message too long" sentence is already plain and stays."""
    if developer_view or exc.text == ERROR_TEXTS["bad_message"]:
        return exc.text
    return CUSTOMER_BUSY_TEXT if exc.status == 409 else CUSTOMER_ERROR_TEXT


def friendly_time(when: datetime, now: datetime | None = None) -> str:
    """'Today 9:14 pm', 'Yesterday 9:14 am' or '12 Dec 9:14 pm', in the clock of `now` (default: this computer)."""
    now = now or datetime.now().astimezone()
    local = when.astimezone(now.tzinfo)
    clock = f"{local.hour % 12 or 12}:{local:%M} {'am' if local.hour < 12 else 'pm'}"
    days_ago = (now.date() - local.date()).days
    if days_ago == 0:
        return f"Today {clock}"
    if days_ago == 1:
        return f"Yesterday {clock}"
    return f"{local.day} {local:%b} {clock}"


def decision_text(outcome: DecisionResult) -> str:
    """One sentence for the admin after a decision."""
    verb = "Approved" if outcome.status == "approved" else "Rejected"
    sentence = f"{verb}: {rupees(outcome.amount_paise)} (refund {outcome.refund_id}, {outcome.method})."
    if outcome.resumed:
        return sentence + " The customer's paused chat was woken up."
    return sentence + " Only the refund was updated (no paused chat)."


# What each error status falls back to when the server's detail is not a plain string.
_FALLBACK = {404: "not_found", 409: "conflict", 502: "failed", 503: "unavailable"}


class SupportApi:
    """Typed calls to the API. Give it any httpx client: the real one (`make_api`) or a TestClient."""

    def __init__(self, client: httpx.Client, per_call_timeouts: bool = False) -> None:
        self.client = client
        # True only for the real client. FastAPI's TestClient warns when it gets a timeout argument.
        self.per_call_timeouts = per_call_timeouts

    def _call(self, method: str, path: str, model: type[T] | Any, timeout: float, **kwargs: Any) -> Any:
        """Send, turn every failure into ApiError, and check the answer's shape with Pydantic."""
        if self.per_call_timeouts:
            kwargs["timeout"] = timeout
        try:
            response = self.client.request(method, path, **kwargs)
        except httpx.ConnectTimeout:
            raise ApiError(None, ERROR_TEXTS["unreachable"]) from None
        except httpx.TimeoutException:
            raise ApiError(None, ERROR_TEXTS["too_slow"]) from None
        except httpx.HTTPError:  # connection refused, dropped, ... (the message is not shown: it may name a host)
            raise ApiError(None, ERROR_TEXTS["unreachable"]) from None

        status = response.status_code
        if status == 422:
            raise ApiError(422, ERROR_TEXTS["bad_message"])  # FastAPI's 422 body is a list: never shown raw
        if status >= 400:
            raise ApiError(status, self._error_text(status, response))
        try:
            return TypeAdapter(model).validate_python(response.json())
        except (ValueError, ValidationError):  # not JSON, or not the shape we know
            raise ApiError(status, f"Unexpected answer from the API (status {status}).") from None

    @staticmethod
    def _error_text(status: int, response: httpx.Response) -> str:
        key = _FALLBACK.get(status)
        if key is None:
            return f"Unexpected answer from the API (status {status})."
        try:
            detail = response.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        return detail if isinstance(detail, str) and detail else ERROR_TEXTS[key]

    def health(self) -> bool:
        try:
            self._call("GET", "/health", dict, READ_TIMEOUT)
        except ApiError:
            return False
        return True

    def customers(self) -> list[CustomerItem]:
        return self._call("GET", "/customers", list[CustomerItem], READ_TIMEOUT)

    def chat(self, customer_id: str, message: str, thread_id: str | None = None) -> ChatResponse:
        body: dict[str, Any] = {"customer_id": customer_id, "message": message}
        if thread_id is not None:
            body["thread_id"] = thread_id
        return self._call("POST", "/chat", ChatResponse, CHAT_TIMEOUT, json=body)

    def threads(self, customer_id: str, limit: int = 20) -> list[ThreadSummary]:
        """The customer's own conversations, newest first."""
        return self._call(
            "GET", "/threads", list[ThreadSummary], READ_TIMEOUT, params={"customer_id": customer_id, "limit": limit}
        )

    def thread(self, thread_id: str, customer_id: str) -> ThreadResponse:
        return self._call(
            "GET", f"/threads/{thread_id}", ThreadResponse, READ_TIMEOUT, params={"customer_id": customer_id}
        )

    def approvals(self) -> list[PendingItem]:
        return self._call("GET", "/approvals", list[PendingItem], READ_TIMEOUT)

    def decide(self, thread_id: str, refund_id: int, approved: bool, note: str = "") -> DecisionResult:
        # refund_id is always sent, so two refunds waiting on one chat never give the "send refund_id" 409
        body = {"approved": approved, "note": note, "refund_id": refund_id}
        return self._call("POST", f"/approvals/{thread_id}", DecisionResult, CHAT_TIMEOUT, json=body)

    def handoffs(self) -> list[HandoffItem]:
        return self._call("GET", "/handoffs", list[HandoffItem], READ_TIMEOUT)


def make_api() -> SupportApi:
    """The real thing: an httpx client pointed at the local API."""
    return SupportApi(httpx.Client(base_url=API_URL), per_call_timeouts=True)
