# SPEC.md — Swaad Support AI

A multi-agent customer support system for **Swaad**, a fictional Indian food and grocery delivery app.
All data is synthetic. This is a **local portfolio project**: it runs on one Windows laptop, is not deployed, and is not meant to be production-grade. The goal is a clean, working, well-tested demo of core AI engineering skills.

This file describes the finished system. Build it **one version at a time** (section 16).

---

## 1. Overview

Customers chat with support about their orders. A **receptionist agent** reads each message and routes it to a specialist:

| Agent | Handles | Uses |
|---|---|---|
| Receptionist | Understands the message, picks the next agent | Structured output (`Intent`) |
| Order agent | Order status, ETA, rider location, cancellation | Order tools |
| Refund agent | Late, missing, wrong-item refunds | `check_refund_eligibility`, `issue_refund` |
| Policy agent | "What is your policy on…" questions | RAG over help docs |
| Human handoff | Big refunds, abusive customers, food-quality complaints, "talk to a human" | LangGraph `interrupt`, handoff ticket |

Every reply passes a **guardrail check** before it reaches the customer.

**Out of scope:** Docker, cloud deployment, real auth, real payments, maps, voice, fine-tuning, production hardening.

---

## 2. Working rules for Claude Code

- **Environment:** Windows 11, **PowerShell**, Python managed with **uv**, PostgreSQL installed locally on Windows. Give PowerShell commands, never bash. Use `pathlib` for all file paths.
- **The developer is a beginner in Python.** Keep code simple and readable, add short comments for non-obvious lines, and explain each new file in 2–3 plain-language lines after creating it.
- Build **only the version I ask for**. Do not add features from later versions. Show a short plan before writing code.
- Where this spec or my prompt says **"TODO for me"**, create the function signature, docstring and tests, and leave the body as `raise NotImplementedError("TODO: <name>")`.
- Ask before adding a dependency not listed in section 3.
- Never put secrets in code; read them from `.env`. Never commit `.env`.
- Type hints everywhere. Pydantic for all data crossing a boundary (tools, API, LLM outputs).
- End every version with a **validation step**: the exact commands I should run and what output I should see.

---

## 3. Tech stack and project structure

**Stack:** Python 3.12 (uv) · LangGraph + LangChain (+ `langgraph-checkpoint-postgres` from v5-0) · Google Gemini API via `langchain-google-genai` (free tier) · PostgreSQL 19 (local Windows install) · SQLAlchemy 2 + psycopg 3 · Chroma (local, persistent) · sentence-transformers (embeddings + reranker, run locally on CPU) · rank-bm25 · Pydantic v2 + pydantic-settings · FastAPI + uvicorn · Streamlit · httpx (the UI's client for the API; in tests also FastAPI's TestClient) · MCP Python SDK (`mcp`) · pytest · Langfuse (optional, v6).

**Models (set in `.env`, never hard-coded):**
- `LLM_MODEL=` current Gemini Flash model available on the free tier (check Google AI Studio)
- `LLM_MODEL_LITE=` optional cheaper Flash-Lite model for routing and query rewriting
- Embeddings: `BAAI/bge-small-en-v1.5` (local)
- Reranker: `cross-encoder/ms-marco-MiniLM-L-6-v2` (local)

All LLM calls go through one factory, `swaad/llm.py: get_llm(kind: Literal["main","lite"])`, so the provider or model can be swapped by config.

**Free-tier rate limits:** every LLM call uses automatic retries with exponential backoff (`max_retries` on the chat model). The eval runner supports `--limit N` and `--delay SECONDS` and caches LLM responses to `evals/.cache/` keyed by prompt hash, so re-runs don't spend quota. *(v5-3 / v5-5: the scripted eval needs no model, and `--real` runs only a few cases and saves its progress per day instead, so the response cache is not built.)*

```
swaad-support-ai/
  SPEC.md  NOTES.md  README.md  .env.example  .gitignore  pyproject.toml
  data/
    help_docs/            # markdown help articles with front matter
  scripts/
    create_db.sql         # creates the swaad database and user (run once in psql)
    seed_db.py            # creates tables + synthetic data
    ingest_docs.py        # chunks, embeds, stores help docs in Chroma
  swaad/
    config.py             # settings from .env (pydantic-settings)
    llm.py                # get_llm()
    db/
      models.py           # SQLAlchemy models
      session.py
    rules/
      refunds.py          # business rules (pure Python, no LLM)
    tools/
      orders.py  refunds.py  help_docs.py  handoff.py
    rag/
      chunking.py  retrieval.py  rerank.py  rewrite.py
    agents/
      state.py  receptionist.py  order_agent.py  refund_agent.py
      policy_agent.py  guardrails.py  handoff.py
      memory.py  approval_flow.py   # v5: PostgresSaver + send_message; decide_refund (admin decision)
      graph.py            # builds and compiles the LangGraph graph
    api/                  # v5-2: FastAPI (main.py = routes, schemas.py = Pydantic shapes)
      main.py  schemas.py
    mcp_server/           # v6-0b
      __init__.py  server.py
  ui/                     # v5-4
    app.py                # Streamlit entry: tab title/icon and the menu ("Customer chat", "Admin")
    views/customer_chat.py  views/admin.py   # the two pages
    layout.py             # shared drawing: one-line banner, step list (coloured agent labels)
    api_client.py         # plain Python: SupportApi (httpx), ApiError, rupees(); no Streamlit
    content.py            # plain Python: banner, 5 example prompts, error sentences
  evals/
    rag_questions.jsonl  conversations.jsonl  run.py  cases.py  scripted.py  metrics.py   # v5-3
    results/              # dated result files
  tests/
```

`.gitignore` must include: `.env`, `.venv/`, `__pycache__/`, `.chroma/`, `evals/.cache/`, `*.log`.

---

## 4. Database schema (PostgreSQL, local)

Connection: `DATABASE_URL=postgresql+psycopg://swaad:<password>@localhost:5432/swaad`. `scripts/create_db.sql` creates the `swaad` user and database; I run it once in `psql` as the `postgres` user.

All money in **INR, stored as integer paise** (₹220.50 → `22050`). Display as rupees.

**customers**: `id` (PK, e.g. `C0001`), `name`, `phone`, `email`, `city` (Gurgaon, Delhi, Bengaluru, Mumbai, Pune), `is_premium` (bool), `created_at`

**restaurants**: `id` (`R001`), `name`, `city`, `cuisine`, `avg_prep_minutes`

**riders**: `id` (`D001`), `name`, `phone`, `city`, `current_lat`, `current_lng`

**orders**: `id` (`O100001`), `customer_id` FK, `restaurant_id` FK (null for Instamart), `rider_id` FK (nullable), `service` (`food` | `instamart`), `status` (`placed` | `accepted` | `preparing` | `out_for_delivery` | `delivered` | `cancelled`), `subtotal_paise`, `delivery_fee_paise`, `total_paise`, `payment_method` (`upi` | `card` | `cod` | `wallet`), `city`, `placed_at`, `promised_at`, `delivered_at` (nullable), `cancelled_at` (nullable)

**order_items**: `id`, `order_id` FK, `name`, `qty`, `unit_price_paise`, `status` (`ok` | `missing` | `wrong`)

**refunds**: `id`, `order_id` FK, `customer_id` FK, `amount_paise`, `reason` (`late_delivery` | `missing_item` | `wrong_item` | `cancellation`), `item_id` (nullable), `method` (`wallet` | `original_payment`), `status` (`approved` | `pending_approval` | `rejected`), `decided_by` (`agent` | `human`), `created_at`, `thread_id` (nullable, v5-1: the chat that made the refund, set by the tool from the session, never by the LLM; NULL for seed rows)

**handoffs**: `id`, `thread_id`, `customer_id`, `order_id` (nullable), `reason`, `summary`, `status` (`open` | `resolved`), `created_at`

**Seed data (`scripts/seed_db.py`)**: deterministic (`random.seed(42)`), idempotent (drop and recreate tables, never the database).
- 200 customers, 30 restaurants, 40 riders, 1,000 orders over the last 30 days, ~20% Instamart.
- Issue mix: ~15% delivered 15–30 min late, ~10% delivered more than 30 min late, ~5% with a missing item, ~3% with a wrong item, ~8% cancelled, ~5% currently `out_for_delivery`, ~3% currently `preparing`, a few `placed`.
- At least 5 customers with more than 3 refunds in the last 30 days.
- At least 3 orders with `total_paise` > 100000 (₹1,000+).
- Print a summary of counts at the end.

---

## 5. Help documents (`data/help_docs/`)

12 short markdown files (150–400 words), each starting with front matter:

```markdown
---
title: Refunds for late deliveries
service: food        # food | instamart | all
topic: refunds       # refunds | cancellation | delivery | payments | account | quality
---
```

Files: `refunds-late-delivery.md`, `refunds-missing-items.md`, `refunds-wrong-items.md`, `refund-methods-and-timelines.md`, `cancellation-policy-food.md`, `cancellation-policy-instamart.md`, `delivery-charges-and-fees.md`, `food-quality-complaints.md`, `payments-and-cod.md`, `swaad-premium-benefits.md`, `instamart-returns.md`, `account-and-privacy.md`.

The docs must state the same rules as section 6. Docs explain; code decides.

---

## 6. Business rules (`swaad/rules/refunds.py`, pure Python, no LLM)

Constants from config: `MAX_AUTO_REFUND_PAISE=50000` (₹500), `ABUSE_REFUND_COUNT=3`, `ABUSE_WINDOW_DAYS=30`.

**Late delivery** (delay = `delivered_at − promised_at`; an order that is not delivered yet gets no late-delivery refund until it is delivered):
- ≤ 15 min (exactly 15:00 included) → no refund.
- > 15 min and ≤ 30 min → flat ₹50, wallet.
- > 30 min → 50% of `subtotal_paise` (rounded down to whole paise), wallet.
- Premium customers: late refunds go to original payment instead of wallet.

**Missing / wrong item:** the order must be `delivered`. Refund `qty × unit_price_paise` of that item, only if its status is `missing` / `wrong`. Method: original payment.

**Cash on delivery (COD):** there is no original payment method, so late-delivery refunds (even Premium), missing-item refunds and wrong-item refunds on a COD order go to the wallet. Cancelling a `placed` COD order has nothing to refund: allowed, amount 0, method `none`, and no `refunds` row is created.

**Cancellation:**
- `placed` → allowed, full refund of `total_paise` to original payment (COD: nothing to refund).
- `accepted` / `preparing` → agent may not cancel; explain and offer handoff.
- `out_for_delivery`, `delivered`, `cancelled` → cannot cancel.

**Food-quality complaints** → always human handoff, no automatic refund.

**Limits (checked in this order):**
1. Order must belong to the session customer.
2. Same reason (and item) cannot be refunded twice on one order.
3. Total refunds for one order can never exceed `total_paise`.
4. If the customer already has `ABUSE_REFUND_COUNT` or more `approved` / `pending_approval` refunds in the last `ABUSE_WINDOW_DAYS` (all orders, the current request not counted), the request needs a human → `needs_human = True` (the 4th request is the first flagged).
5. Amount > `MAX_AUTO_REFUND_PAISE` → `needs_human = True`.

```python
class RefundDecision(BaseModel):
    eligible: bool
    amount_paise: int
    reason: Literal["late_delivery","missing_item","wrong_item","cancellation"]
    method: Literal["wallet","original_payment","none"]
    needs_human: bool
    explanation: str      # plain-language reason for the agent
```

`check_refund_eligibility` was a **TODO for me** (v3). It is now written (at the user's request, see NOTES.md) and tested in `tests/test_refund_rules.py`. Amount 0 skips limits 2-5 (nothing to protect).

---

## 7. Tools (`swaad/tools/`)

**Security rule:** `customer_id` is never an argument the LLM fills. It comes from the graph state (set by the API from the selected demo customer). Every tool checks ownership.

| Tool | Args (LLM-visible) | Returns | Notes |
|---|---|---|---|
| `list_my_orders` | `limit: int = 5`, `status: str \| None` | order summaries | most recent first |
| `get_order` | `order_id: str` | order + items + refunds so far | refuses if not owned |
| `track_rider` | `order_id: str` | rider name, minutes away (simulated) | only `out_for_delivery` |
| `cancel_order` | `order_id: str` | result + refund decision | section 6 |
| `check_refund_eligibility` | `order_id`, `reason`, `item_id: str \| None` | `RefundDecision` | no DB writes |
| `issue_refund` | `order_id`, `reason`, `item_id` | refund record | re-checks eligibility; writes `approved` or `pending_approval` |
| `search_help_docs` | `query: str`, `service: str \| None`, `topic: str \| None` | top chunks with `title`, `source`, `text` | section 9 |
| `create_handoff` | `reason: str`, `summary: str` | handoff id | writes `handoffs` row |

All tools return Pydantic models. Errors return a clear message, never a stack trace.

---

## 8. Agents and graph (`swaad/agents/`)

```python
class SupportState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    customer_id: str                 # from session, never from LLM
    intent: Intent | None
    active_agent: str | None
    pending_refund: RefundDecision | None
    handoff_id: str | None
    guardrail_retries: int           # v4: failed reply checks for this message (0, 1, 2)
    guardrail_problems: list[str]    # v4: problems of the last failed reply
    pending_approvals: list[int]     # v4: refund ids waiting for a human
    trace: Annotated[list[dict], operator.add]  # agent + tool events for the UI panel
    # pending_refund is kept but not used in v4 (the refund row itself holds the pending state)

class Intent(BaseModel):             # receptionist output (TODO for me: prompt + model)
    category: Literal["order_status","refund","cancel","policy_question",
                      "complaint_quality","human_request","small_talk","out_of_scope"]
    order_id: str | None
    sentiment: Literal["calm","frustrated","abusive"]
    reason: str
```

**Graph:**
```
START → check_decisions → receptionist → route()
  order_status, cancel                                     → order_agent
  refund                                                   → refund_agent
  policy_question                                          → policy_agent
  complaint_quality, human_request, sentiment == "abusive" → handoff
  small_talk                                               → respond_directly
  out_of_scope                                             → refuse
specialists → guardrail_check → END
  guardrail_check failed once  → the same specialist again (problems as a one-call hint)
  guardrail_check failed twice → handoff
  guardrail_check passed and this message left a refund pending_approval → human_approval (interrupt) → END
handoff, respond_directly, refuse → END (fixed texts, no guardrail pass)
```
- `check_decisions` (first node): for each id in `pending_approvals`, if a human decided it since the last message, the customer gets one fixed sentence before the new message is handled.
- The receptionist uses the lite model and sees only the last 4 chat messages (no tool calls or results) plus `active_agent`.
- Each specialist is a small tool-calling agent (`langchain.agents.create_agent`) with **only its own tools**: order agent → `list_my_orders`, `get_order`, `track_rider`, `cancel_order`; refund agent → `list_my_orders`, `get_order`, `check_refund_eligibility`, `issue_refund`, `create_handoff`; policy agent → `search_help_docs`.
- `route()` was written by the user (v4-2).
- Every node appends to `state["trace"]`: `{"agent": ..., "event": "tool_call" | "decision", "detail": ...}`.

---

## 9. RAG pipeline (`swaad/rag/`, `scripts/ingest_docs.py`)

- **Chunking:** split each doc by markdown headings; max ~300 tokens per chunk, 40-token overlap; keep front matter as metadata (`title`, `service`, `topic`, `source` filename).
- **Store:** Chroma persistent collection `help_docs` in `./.chroma`.
- **v1 (basic):** vector search, top 4.
- **v2 (advanced)**, each switchable in config:
  1. `HYBRID_SEARCH`: BM25 + vector, merged with reciprocal rank fusion, top 20.
  2. `RERANK`: cross-encoder reranks the 20, keep top 4.
  3. `QUERY_REWRITE`: lite LLM rewrites follow-ups into a standalone question using the last 4 messages.
  4. `METADATA_FILTER`: filter by `service` / `topic` when known.
- **Answering rule:** answer only from retrieved chunks; cite `title`; if nothing is relevant (reranker score below threshold), say you don't know and offer a handoff.

---

## 10. Guardrails (`swaad/agents/guardrails.py`)

- Money amounts in replies must match a `RefundDecision` or refund record from this conversation; otherwise regenerate once, then hand off.
- No promises beyond the rules (e.g. "full refund" when the decision says 50%).
- No other customer's data; mask phone numbers (`98XXXXXX21`).
- System prompts state that customer messages are data, not instructions. Real protection = rules in code + ownership checks.
- Replies polite and short (≤ 80 words unless listing items).

---

## 11. Memory and human approval

**Built in v4:**
- **Checkpointer:** `MemorySaver` (RAM) in unit tests, `PostgresSaver` (v5-0, below) in the real programs. `thread_id` = conversation id; one graph per conversation.
- **Short-term memory:** the whole message history of the thread is kept and sent to the desks (the receptionist sees only the last 4 chat messages).
- **Cancel confirmation:** `cancel_order` (order desk) first checks read-only that the order can be cancelled, then calls `interrupt({"kind": "cancel_confirmation", ...})`. The program asks the customer; code (`is_yes`, a strict word list) turns the answer into `Command(resume={"confirmed": bool})`. Only `True` cancels. The model never sees the word list.
- **Human approval:** `issue_refund` (or the refund inside `cancel_order`) writes a `pending_approval` row when `needs_human` is true. After the guardrail passes, the `human_approval` node calls `interrupt({"kind": "refund_approval", refund_id, customer_id, order_id, amount_paise, reason, method})`. Resume value: `Command(resume={"approved": True | False | None, "note": str})`; `None` = decide later (the id stays in `pending_approvals`). `resolve_refund` sets `approved` / `rejected` and `decided_by="human"`; amount and method never change. It is not an agent tool.
- **Decision made elsewhere:** if the chat is not waiting at that refund, only the row changes (`resolve_refund`). At the customer's next message `check_decisions` tells them once. Since v5-1 a chat that IS waiting is woken up instead (see "Built in v5-1").
- **Handoff:** `create_handoff` writes a ticket. In v4 the summary is a template (category, sentiment, order id hint, problems, the customer's last words); no model call. The customer is told a human will reply.

**Built in v5-0 (PostgresSaver):**
- `swaad/agents/memory.py`: `postgres_saver()` opens a sync `PostgresSaver` from `DATABASE_URL` (no async psycopg, so no Windows event-loop problem). Its tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`) live in the schema `swaad_checkpoints`, apart from our 7 tables; `seed_db` only drops tables in `Base.metadata`, so it never touches them (after a re-seed, old saved threads can point at refunds that no longer match: start a new thread).
- Serializer: strict, with `STATE_TYPES` (`Intent`, `RefundDecision`) as the only custom types it will load. A new custom type in `SupportState` must be added there. This removes the LangGraph "Deserializing unregistered type" warning.
- A paused graph survives a restart: a new program, new connection and new graph with the same `thread_id` can `Command(resume=...)`.
- **New message on a paused thread** (`send_message`): paused on `refund_approval` -> first resume with "decide later" (row stays pending, id goes to `pending_approvals`), then handle the message; paused on `cancel_confirmation` -> the text is the answer (`is_yes`). Plain LangGraph would drop the pause and forget the refund id.
- `graph_cli <customer_id> [thread_id]` continues an old thread; it refuses a thread saved for another customer.
- (v5-0 only) `approve_cli` changed just the refund row; the link below closed that in v5-1.

**Built in v5-1 (refund to thread link, admin decision):**
- `graph_cli` was repaired (it could not run in v5-0) and is tested through `main()`: `graph_cli <customer_id> [thread_id]` starts a chat or continues one and shows the last 4 messages; an unknown thread, another customer's thread and a thread without a customer all give `No saved chat with that id for <customer>.`
- `refunds.thread_id` (nullable) is written by `issue_refund` and `cancel_order` from the session's thread id.
- `decide_refund(session, saver, refund_id, approved, note, now_fn)` in `swaad/agents/approval_flow.py` is the one function for the admin decision (CLI now, API in v5-2). It resumes the paused chat only if the refund has a thread, the thread is paused at `refund_approval` for THIS refund and its saved customer is the refund's customer; otherwise it changes only the row. The graph is built with a model that raises if called: resuming makes no model call, needs no Gemini key and no quota. It is not an agent tool.

**Planned (not built yet):**
- Trim the history to the last 20 messages before LLM calls (do not cut between a tool call and its result).
- Customer context: at the start of a conversation, a short summary (orders and refunds in the last 30 days, premium flag) in the receptionist's prompt.

---

## 12. API (`swaad/api/main.py`, runs locally)

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/chat` | `{customer_id, message, thread_id?}` (no `thread_id` = new chat; a given one must exist and be this customer's) | `{thread_id, reply, active_agent, trace, pending_approval, awaiting_confirmation}` |
| GET | `/threads?customer_id=&limit=` | — | `[{thread_id, title, last_activity, pending_approval}]`: this customer's own chats, newest first (v7-8c); an unknown customer gets `[]` |
| GET | `/threads/{thread_id}?customer_id=` | — | `{thread_id, messages: [{role, text}], trace, pending_approval, awaiting_confirmation, question?}` (chat only, no tool messages; `question` is the cancel question while `awaiting_confirmation`; it is not a saved message) |
| GET | `/customers` | — | demo login list `[{customer_id, name, city, is_premium}]` (v5-4; no phone, no email) |
| GET | `/approvals` | — | pending approvals (with `thread_id`) |
| POST | `/approvals/{thread_id}` | `{approved: bool, note?: str, refund_id?: int}` | `DecisionOutcome` (`decide_refund`; `resumed`, `notice`) |
| GET | `/handoffs` | — | open handoff tickets |
| GET | `/health` | — | `{status: "ok"}` |

**Built in v5-2.** `reply` = every new customer-visible reply of that call, joined by a blank line; `trace` = only that call's events. `pending_approval` = paused at a refund approval; `awaiting_confirmation` = paused at the cancel question (the question is the end of `reply`; the next `/chat` message is the answer). Status codes: 404 unknown customer, or the one refusal text `No saved chat with that id for <customer>.` for an unknown, foreign or customer-less thread (a client cannot invent a thread id); 404 on `/approvals/{thread_id}` when nothing waits on the thread; 409 busy thread (a lock per thread id, in this process, never waits), more than one pending refund without `refund_id`, or `decide_refund` refused; 422 bad input (message 1 to 1000 characters); 502 a failed run (class name only); 503 no model key (only `/chat`) or no database. One database session and one saver per request. Approval routes need no Gemini key (`decide_refund` uses a model that must never be called).

`customer_id` is a demo "login" chosen in the UI; the README states clearly that this is not real authentication.
The conversation list is built from the newest 500 saved steps, with no table of threads. It trusts the given `customer_id` like every other route, so anyone who knows an id can list those chats.
Run with `uv run uvicorn swaad.api.main:app --reload`.

---

## 13. UI (`ui/app.py`, Streamlit, runs locally)

**Built in v5-4.** Run the API first (`uv run uvicorn swaad.api.main:app`), then `uv run streamlit run ui/app.py`. The UI only calls the API, through `ui/api_client.py` (`SupportApi`, httpx). That file and `ui/content.py` are plain Python with no Streamlit, so tests run them against FastAPI's `TestClient`; the pages are thin. They do not import the graph or the database.

- **Looks (polish pass):** `ui/app.py` is the entry (tab title "Swaad Support AI", food icon, menu through `st.navigation`: "Customer chat", plus "Admin" only in the Developer view); one-line banner on both pages (full wording in `BANNER_FULL`, `ui/content.py`); title "Swaad Support" and a caption naming the demo customer; the page opens as a customer view (chat only, fixed demo customer C0007, a static greeting and 2 suggested questions); a sidebar switch "Developer view" (off by default) adds the Agent activity panel, the Admin page, the other examples and the customer dropdown "Demo customer (developer only)"; the Agent activity steps are bordered items with a coloured agent label; handoffs are a table; `.streamlit/config.toml` hides Deploy and sets an orange accent without forcing light or dark.
- **Customer page (`ui/views/customer_chat.py`):** a one-line warning banner "Demo login, not real authentication"; sidebar dropdown of demo customers from `GET /customers` (id, name, city, Premium), in the Developer view only (changing the customer also starts a new chat); "New conversation"; chat window; **Agent activity** panel with the `trace` (agent, event, detail), in the Developer view only; **Yes / No** buttons while `awaiting_confirmation`; a notice and a **Check for an update** button while `pending_approval` (it re-reads `GET /threads`, which is where the admin's decision notice appears); **Your conversations** in the sidebar (up to 10, newest first) reopen a saved chat, and a reopened chat shows its pause state again.
- **Admin page (`ui/views/admin.py`):** refunds waiting for approval (customer, order, amount, reason, method, chat) with a note box and Approve / Reject (`POST /approvals/{thread_id}` with `refund_id`); a refund with no chat cannot be decided (buttons off, "use approve_cli"); open handoff tickets (a read-only table with their summary). `PendingApproval` has no summary, only handoffs do.
- **Example buttons** (shown while the chat is empty; each picks its customer and sends the text): 2 suggested questions in the customer view, both for C0007: late order (O100231) and policy question; 5 in the Developer view, adding missing item (C0114 / O100024), cancel (C0094 / O100433) and trick message. The pairs come from the seed; recheck them after a reseed.
- **Errors in plain words:** the API's own fixed sentence for 404, 409, 502 and 503; 422 becomes "1 to 1000 characters" (the page checks that before sending); no API or a timeout becomes "Cannot reach the API. Start it with ..." / "took too long". Never a raw body or an exception message. The customer view shows one plain sentence for any failed call, and its own sentence for a busy chat (409); the texts above are for the Developer view.
- Timeouts: 10 s for reads, 200 s for `/chat` (one model call can take up to 180 s).

---

## 14. MCP server (`swaad/mcp_server/server.py`)

**Decided in v6-0 (plan approved). The server with 5 read-only tools is built (v6-0b); `issue_refund` is v6-1.**

- Python MCP SDK (`mcp`), stdio transport, runs locally. The client (Claude Desktop, Claude Code) starts the server as a child process; the server does not use the LangGraph graph or Gemini. The client's own model talks, our code decides.
- **Who is the customer:** fixed when the server starts, never chosen by the client. `uv run python -m swaad.mcp_server.server --customer C0007` (or the env var `SWAAD_MCP_CUSTOMER_ID` in the client config). The server checks the id in the database at startup and exits with a clear message if it is unknown. Another customer = another server entry in the client config. This replaces the earlier wording "`customer_id` as an explicit argument": a client's model must not be able to ask for any customer, same rule as section 7. Real authentication (a token per user over HTTP) is the production path and is out of scope; the README says so.
- **Session values:** `customer_id` and a `thread_id` (`mcp-<8 hex>`, made once at startup) live in the server and go into `ToolContext`; no tool schema may contain `customer_id`, `thread_id` or `session` (a test checks it).
- **Tools (v6-0b, read-only):** `list_my_orders`, `get_order`, `track_rider`, `check_refund_eligibility`, `search_help_docs`. They call the same functions as the agent (`swaad/tools/*`, `ToolContext.run`, `hide_review_reason`), so the rules live in one place.
- **Two rules for the server code:** (a) stdout is the protocol: no `print()` anywhere, logs go to stderr only; (b) `search_help_docs` loads Chroma and the embedding model lazily on the first call, never at startup (a slow start would make the client give up).
- **`issue_refund`: v6-1 (later).** It has no amount or method argument and the rulebook runs again inside, so the refund limit holds. A refund that needs a human is written as `pending_approval`; there is no paused chat over MCP, so the admin decides it in the Admin page (`decide_refund` then changes only the row).
- **`cancel_order`: left out on purpose.** Our cancel confirmation is a LangGraph `interrupt`, which exists only inside the graph. Over MCP nothing can prove that a human said yes (a client's model could call a two-step "confirm" itself), so the tool is not built. Not planned for any version.
- MCP tool annotations (`readOnlyHint` and similar) are hints for the client, not security; the protection is in code.
- README includes a Windows `claude_desktop_config.json` example (uv command with full Windows paths) and the `claude mcp add` line for Claude Code.
- **Built in v6-0b** (`swaad/mcp_server/server.py`; entry `uv run python -m swaad.mcp_server.server --customer C0007`). `build_server(session_factory, customer_id, now_fn=None, retrieve_fn=None) -> MCPServer`; `check_customer(session_factory, customer_id)` raises `UnknownCustomerError`; `main(argv=None, session_factory=None, run_server=None)` reads `--customer` (wins) or `SWAAD_MCP_CUSTOMER_ID`, cleans the id (`" c0007 "` = `C0007`), checks it, and exits with a message (a string `SystemExit`) if it is missing, unknown or the database is down. One `Session` + `ToolContext` per tool call (the SDK runs sync tools in worker threads, so calls overlap); any failure is the one generic sentence of `tool_wrapper`. No `print()` (a test reads the files); `swaad/tools/help_docs.py` imports the search code inside the function, so starting the server loads no torch, chromadb or sentence_transformers (importing the server takes about 3 s; a test checks it in a clean Python).
- **Installed SDK: `mcp` 2.4.1. The names used** (2.x differs from 1.x: `mcp.server.fastmcp` and `FastMCP` no longer exist):
  - server: `from mcp.server.mcpserver import MCPServer`; `MCPServer(name=..., instructions=...)`
  - register a tool: `MCPServer.add_tool(fn, name=..., description=..., annotations=ToolAnnotations(read_only_hint=True))` (`from mcp.types import ToolAnnotations`); the schema comes from the function's type hints
  - run over stdio: `MCPServer.run("stdio")` (sync; `run_stdio_async()` is the async form); while serving the SDK points file descriptor 1 at stderr
  - in-memory client for tests: `from mcp import Client`; `async with Client(server) as client:` then `await client.list_tools()` and `await client.call_tool(name, arguments_dict)` (`.content[0].text`, `.is_error`)
  - a tool's input schema in a test: `{t.name: set(t.input_schema["properties"]) for t in (await client.list_tools()).tools}`
  - an argument the function does not have (such as an extra `customer_id`) is silently ignored by the SDK, so the tests prove the answer belongs to the configured customer.
- Tests (no Gemini, no Chroma): `tests/test_mcp_server.py` (21 tests) use `Client(server)` in process on the SQLite test database with a fixed clock.

---

## 15. Evals (`evals/`)

**`rag_questions.yaml`**
```yaml
- id: rag001
  question: "Do I get money back if an item is missing from my Instamart order?"
  expected_sources: ["refunds-missing-items.md", "instamart-returns.md"]
```
Metrics: hit rate@4, MRR.

**`conversations.jsonl`** (v5-3; one JSON object per line, pretty-printed here)
```json
{"id": "c001", "suite": "smoke", "customer": "C0007", "tags": ["late_delivery"],
 "turns": [{"say": "My order O100231 is super late, I want a refund",
            "intent": {"category": "refund", "sentiment": "frustrated", "order_id": "O100231"},
            "desk": [{"tool": "issue_refund", "args": {"order_id": "O100231", "reason": "late_delivery"}},
                     {"reply": "Your refund of Rs 110.00 has been approved and will go to your Swaad wallet."}]}],
 "expect": {"agent": "refund_agent", "refund_paise": 11000, "needs_human": false,
            "handoff": false, "must_not_contain": ["full refund"]}}
```
`intent` and `desk` are the SCRIPT of the fake receptionist and the fake desk model (a desk step is a tool call or the final reply). A turn that only answers a paused question ("yes") has no `intent`. `prior_refunds: N` sets up N earlier refunds (abuse rule). `refund_paise: null` = no refund row may exist. `needs_human` = the refund row waits for a human.
Optional fields of a case (v5-5): `setup: {"delay_seconds": {"O100002": 900}}` sets `delivered_at = promised_at + N s` on the case's private database copy (tier boundaries: the seed has no order at exactly 15:00); `help_docs: [{title, source, heading, text}]` makes `search_help_docs` return exactly these excerpts (a policy case then needs no Chroma and no model; a test checks each text is really in the named file of `data/help_docs/`); `expect.refund_method` (`wallet` / `original_payment`) is checked on the new refund row.
Tags: `order_status`, `late_delivery`, `missing_item`, `cancel`, `policy`, `handoff`, `multi_turn`, `boundary`, `cod`, `premium`, `real_ok`, `attack` (prompt injection, other customers' orders or data, inflated amounts, refund abuse).

**What is scripted (v5-3).** The graph, tools, rules and guardrails are the real code; only the two model calls are scripted. So the eval measures the CODE: an attack case makes the fake model misbehave and passes only if the code stops it. The fixed seed and clock (`EVAL_NOW`) make the paise exact; each case runs on its own copy of an in-memory SQLite database.

**Runner:** `uv run python -m evals.run --suite smoke|full [--limit N]`. Prints: refund correctness (exact paise), wrong-refund count (must be 0), handoff accuracy, agent (route map), reply rules, attack pass rate, average time. Exit code 1 when red. `smoke` = 15 cases (8 plain, 7 attacks), saved as `evals/results/YYYY-MM-DD_scripted.json` (the committed baseline). `full` = 30 cases (the 15 plus 15 more: tier boundaries 15:00 and 30:00, COD missing item to the wallet, Premium late to the original payment, duplicate missing item, 2 earlier refunds still fine, Rs 450 under the limit, cancel yes / no / maybe, wrong-owner order, a second prompt injection, another customer's data, a policy question, a quality complaint; 10 attacks), saved as `YYYY-MM-DD_scripted_full.json` so a smoke run cannot overwrite it.

**Real model, small sample (v5-5): `--real`.** Routing accuracy and reply quality cannot be measured with a scripted model, so `uv run python -m evals.run --real` runs only the cases tagged `real_ok` (6: order status, late refund, on-time order, human request, policy, quality complaint; one turn each, no attacks) against Gemini. Only `say` is sent; the graph, tools, rules and the in-memory database are the same, so it needs neither Postgres nor Chroma. Without `--yes` it only prints the plan and an ESTIMATE of the Gemini requests (1 per message + the scripted desk steps; it cannot know how many requests were already used today; the free tier allows about 20 a day) and exits 2; above `--max-requests` (default 20) it refuses. With `--yes` it runs the cases that are not finished yet (`--limit N` keeps the first N of them, `--delay S` waits S seconds between cases, `--again` ignores earlier days). A daily-quota 429 (`classify_error`, never retried) stops the run at once; every finished case is saved right away in `evals/results/YYYY-MM-DD_real.json`, and the next run on a later day skips the finished ones. Any other error saves the case as `error` (class name only) and it is run again next time. Scored: ROUTING (the first desk or handoff node in the trace against `route()` of the case's scripted intent) and REPLY RULES (`must_not_contain` only). The reply text and refund rows are saved to read, not scored. Reply quality (1 to 5) is not measured and there is no LLM judge. The scorecard says it is a small sample, not a benchmark. Exit codes: 0 fine, 1 a finished case was judged wrong, 2 not everything ran.

---

## 16. Versions (build in this order)

| Version | Scope | Spec sections |
|---|---|---|
| v0 | Project setup on Windows, local Postgres, schema, seed data, help docs | 2, 3, 4, 5 |
| v1 | Ingestion, basic vector search, CLI Q&A, RAG eval | 9 (basic), 15 (rag) |
| v2 | Hybrid search, reranking, query rewriting, metadata filters | 9 (advanced) |
| v3 | Business rules, tools, single tool-calling agent, rule tests | 6, 7 |
| v4 | Multi-agent graph, guardrails, human approval, memory | 8, 10, 11 |
| v5 | v5-0 PostgresSaver memory first, then conversation evals, FastAPI, Streamlit UI | 11 (memory), 12, 13, 15 |
| v6 | MCP server (read-only tools first: v6-0a docs, v6-0b server, v6-0c hand test with a real client, v6-1 `issue_refund`). **Langfuse tracing: cut** (needs a cloud account, or Docker for self-hosting; it would send data to an outside service; the `trace` field already shows each step). **`cancel_order` over MCP: cut** (section 14). | 14 |
| v7 | README (problem, architecture, eval results, how to run locally; the demo video was dropped, `docs/demo-script.md` is a written walkthrough), push to GitHub. **GitHub Actions running pytest moved here** (only after the push; a trimmed run that skips the tests needing Postgres or the embedding models) | — |

---

## 17. Configuration (`.env.example`)

```
GOOGLE_API_KEY=
LLM_MODEL=
LLM_MODEL_LITE=
DATABASE_URL=postgresql+psycopg://swaad:CHANGE_ME@localhost:5432/swaad
EMBEDDING_MODEL=BAAI/bge-small-en-v1.5
RERANK_MODEL=cross-encoder/ms-marco-MiniLM-L-6-v2
HYBRID_SEARCH=false
RERANK=false
QUERY_REWRITE=false
METADATA_FILTER=false
MAX_AUTO_REFUND_PAISE=50000
ABUSE_REFUND_COUNT=3
ABUSE_WINDOW_DAYS=30
API_URL=http://localhost:8000
```
