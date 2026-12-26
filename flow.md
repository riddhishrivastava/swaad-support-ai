# How the code runs

**Rule:** every session adds or updates the flow it changed.

## 1. Settings (`swaad/config.py`)

1. Python imports `swaad/config.py`. It works out the project root (the folder above `swaad/`) and points `ENV_FILE` at `.env` in that root.
2. Some code calls `get_settings()`.
3. The first call builds a `Settings` object. pydantic-settings reads the environment variables and the `.env` file.
4. `database_url` is required: if `DATABASE_URL` is missing, building `Settings` fails. The other fields have defaults, including the four v2 switches `hybrid_search`, `rerank`, `query_rewrite`, `metadata_filter` (`metadata_filter` is `True`, the others `False`) and the v3 refund limits (`max_auto_refund_paise` 50000, `abuse_refund_count` 3, `abuse_window_days` 30).
5. Other keys in `.env` (for later versions) are ignored, not errors.
6. `@lru_cache` keeps that object. Every later call to `get_settings()` returns the same one.

## 2. Database connection (`swaad/db/session.py`)

1. Code calls `get_session()`, usually as `with get_session() as session: ...`.
2. `get_session()` asks `_session_factory()` for a session factory, then calls it to make a new `Session`.
3. `_session_factory()` builds the factory once (cached) and binds it to the engine from `get_engine()`.
4. `get_engine()` builds the SQLAlchemy engine once (cached), using `database_url` from `get_settings()` (flow 1).
5. Nothing connects to PostgreSQL when the file is imported. The engine is only created the first time it is needed.

## 3. Seed (`scripts/seed_db.py`)

Run with `uv run python -m scripts.seed_db`.

1. `main()` takes the current time as `now`. Every timestamp is relative to it.
2. `generate_seed_data(now)` builds all rows in memory. It starts with `random.seed(42)`, so the data is the same each run.
3. It makes 200 customers, 30 restaurants and 40 riders, and groups restaurants and riders by city.
4. `pick_heavy_customers` chooses 5 non-premium customers (never C0007) who will get several refunds.
5. `plan_orders` plans 999 orders with the exact scenario counts. The heavy customers get their orders first. 200 orders become Instamart, and 3 are marked as big late orders.
6. `make_order` builds each order with its items, delivery fee, times, rider and payment method. `trim_to_cap` keeps normal orders under Rs 1,000.
7. `make_known_order` builds the planted order for C0007. It goes in at position 230, so it becomes O100231.
8. `assign_ids` numbers the orders (O100001...) and the items (OI0000001...).
9. `make_heavy_refunds` creates one approved refund for each refundable order of the heavy customers.
10. Back in `main()`, `reset_tables()` drops and recreates the 7 tables (never the database), using the engine from flow 2.
11. `save()` opens a session and inserts parents first (customers, restaurants, riders), then orders with their items, then refunds. It commits once.
12. `print_summary()` reads the counts back from the database and prints them.

## 4. Ingest help docs (`scripts/ingest_docs.py`)

Run with `uv run python -m scripts.ingest_docs`.

1. `main()` gets settings (flow 1). `embedding_model` defaults to `BAAI/bge-small-en-v1.5`, or comes from `EMBEDDING_MODEL` in `.env`.
2. `load_chunks()` reads every `data/help_docs/*.md` file as UTF-8, in sorted order, and calls `chunk_document(filename, text)` for each.
3. `chunk_document` (in `swaad/rag/chunking.py`) calls `parse_front_matter`: it reads `title`, `service` and `topic` from the `---` block and fails with a clear error if one is missing.
4. `split_sections` cuts the body at each `## ` line. The `# ` title line is dropped.
5. For each section, `split_long_text` keeps it whole if it is 230 words or fewer. Longer text is cut into windows of 230 words that overlap by 30 words.
6. Each piece becomes a `Chunk`: id `<filename>::<heading-slug>` (`-2`, `-3` added if the id is already used), text `## heading` plus body, and metadata (title, service, topic, source, heading).
7. `main()` loads the embedding model and turns all chunk texts into normalized vectors. The model downloads on the first run only.
8. `store_chunks` opens Chroma in `.chroma/`, deletes the `help_docs` collection if it exists, creates it again (cosine distance) and adds all chunks. Running twice never gives duplicates.
9. `print_summary` prints chunks per document and the total (48 for the 12 docs).

## 5. Search (`scripts/search_cli.py`, `swaad/rag/search.py`)

1. `search_cli` calls `split_service_flag` (`scripts/cli_args.py`): it removes `--service food|instamart|all` (or `--service=food`) from the words and joins the rest into the question. A bad or missing service value, or an empty question, prints a message and stops.
1b. `retrieve(query, k=4, service=service)` runs (section 8). With every switch off and no service it is exactly `search(query, 4)`. With `METADATA_FILTER` off the service is ignored.
2. `search(query, k)` opens `.chroma` (paths from `swaad/rag/constants.py`). If the folder or the `help_docs` collection is missing it raises `CollectionNotFoundError`, and the CLI says to run `scripts.ingest_docs`.
3. The embedding model loads once per process (`lru_cache`). `QUERY_PREFIX` is put in front of the question, then the question becomes a normalized vector.
4. Chroma returns the 4 nearest chunks with distances. `to_results` converts them to `SearchResult` objects with score = 1 - distance.
5. `format_result` prints rank, score, source, heading and the first 200 characters of each.

## 6. Ask (`scripts/ask_cli.py`, `swaad/rag/answer.py`)

1. `ask_cli` reads `--service` and the question the same way as `search_cli` (empty means usage line and stop) and calls `answer_question(question, service=service)`.
2. With no injected `llm`, `_check_settings` fails with `MissingApiKeyError` if `GOOGLE_API_KEY` or `LLM_MODEL` is empty, before any slow search.
3. `retrieve` (the default `search_fn`) returns the top 4 chunks: called as `search_fn(question, k)` without a service (the v1 call), or `search_fn(question, k, service=service)` with one. If there are none, the LLM is skipped and the reply is "I could not find that in the help docs."
4. `build_prompt` lists the chunks as `[1] Title | Source | Section` plus text, then the question. `SYSTEM_PROMPT` holds the rules and is sent as the system message.
5. `call_gemini` sends both to Gemini through `langchain-google-genai` with structured output and returns an `LLMReply` (`answer`, `used_excerpts`). Non-integers in `used_excerpts` are dropped.
6. `answer_question` builds `sources` only from the used excerpt numbers (out-of-range ignored), as unique files in rank order. If the answer is the "could not find" text (trimmed, ignoring case), sources are empty. The CLI prints the answer, and a `Sources:` list only if there are any.
7. Any other exception prints one line with the exception class name only.

## 7. RAG eval (`scripts/eval_rag.py`)

Run with `uv run python -m scripts.eval_rag`. Add `--hybrid`, `--rerank` and/or `--filter` to force those switches on (`--filter` can be combined with the others).

1. `load_questions` reads `evals/rag_questions.jsonl` line by line into `EvalQuestion` objects. A bad line fails with the file name and line number.
2. The script prints which mode it runs, e.g. `Mode: hybrid (BM25 + vector) + rerank + service filter` (the flags or the `HYBRID_SEARCH` / `RERANK` / `METADATA_FILTER` settings decide). With the filter on it also prints how many questions have a `service` (the rest run unfiltered). For each question, `retrieve(question, k=4, hybrid=..., rerank=..., service=..., metadata_filter=...)` returns 4 chunks (flow 8); `service` is the question's own `service` value, used only when the filter is on. With both off that is exactly `search()` from flow 5. No LLM is called.
3. `first_hit_rank` finds the 1-based position of the first chunk whose source is in `expected_sources`, or `None`.
4. The script prints the rank (or `MISS`) per question.
5. `summarize` turns all ranks into hit rate@4, rank-1 rate and MRR (a MISS counts as 0). Missed question ids are listed.

## 8. Hybrid retrieval and reranking (`swaad/rag/retrieval.py`, `swaad/rag/rerank.py`)

Used by the eval only so far. `search.py` only gained the optional `rerank_score` field.

1. `retrieve(query, k, hybrid, rerank)` decides the mode: `None` reads `HYBRID_SEARCH` / `RERANK` from settings, `True`/`False` overrides it.
2. Both off: it returns `search(query, k)`. Nothing else runs, so the result is the same as v1.
3. On: `hybrid_candidates` asks vector search for 20 chunks, and loads all 48 chunks from Chroma once (`load_chunks`, cached).
4. `tokenize` cleans text the same way for every chunk and for the query: lowercase, split into words, drop common words (`STOP_WORDS`), strip word endings (`stem`: cities -> city, delivering -> deliver). `bm25_search` scores the cleaned chunks with BM25 and keeps the top 20 that share at least one word with the cleaned query.
5. `reciprocal_rank_fusion` gives each chunk 1/(60 + rank) from each list and adds them up. Chunks are matched by their text. Best total first; the score on each result is now this RRF score.
6. Hybrid on, rerank off: `retrieve` keeps the first `k` of the merged list.
7. Metadata filter (`METADATA_FILTER`, or `metadata_filter=True`): `retrieve` also takes `service` / `topic`. With the switch off they are ignored. With it on and a value given: vector search passes a Chroma `where` (`build_where`: service `food` becomes service IN (food, all); topic is an exact match; both = AND), and BM25 first drops chunks that fail `chunk_matches` (the same rule in Python). So the 28 general (`all`) chunks stay searchable. An unknown label raises `ValueError`.
8. Rerank on: `retrieve` takes 20 candidates (`search(query, 20)`, or `hybrid_candidates` if hybrid is on). `rerank()` gives the question and the 20 chunk texts to the scorer. The real scorer, `cross_encoder_score`, loads `cross-encoder/ms-marco-MiniLM-L-6-v2` once (`lru_cache`, downloads on the first run) and scores each (question, chunk) pair. Each chunk is copied with `rerank_score` set (`score` is unchanged), the list is sorted best first, and the top `k` are returned. An empty candidate list returns `[]` without loading the model.

## 9. Refund rules (`swaad/rules/refunds.py`)

Pure Python, no database, no LLM. Called by the refund tools and `cancel_order` (flow 10b).

1. The caller builds `OrderData`, `ItemData` and `PastRefund` objects from database rows. Their datetimes must have a timezone (`AwareDatetime`), or pydantic rejects them.
2. `late_delay_tier(delay)` sorts a delay into `none` (15:00 or less), `flat` (up to 30:00) or `half` (more than 30:00). `late_refund_amount_paise` turns that into 0, 5000 or `subtotal // 2`.
3. `item_refund_amount_paise` returns qty x unit price for a `missing` / `wrong` item, otherwise 0.
4. `cancellation_rule` allows only `placed` (full total; COD = 0), offers a handoff for `accepted` / `preparing`, refuses the rest.
5. `choose_refund_method` picks wallet / original payment / none (COD refunds go to the wallet; COD cancellation = none).
6. `check_refund_eligibility(...)` combines these with the 5 limits (ownership, duplicate, order total, abuse = 3 or more refunds already in 30 days, Rs 500). Late and item refunds need a delivered order; limits are skipped at amount 0. Help docs and SPEC section 6 state the same rules (checked in v3-6).
7. The three limits come from `Settings` (flow 1): `max_auto_refund_paise`, `abuse_refund_count`, `abuse_window_days`.

## 10. Read tools (`swaad/tools/`)

Plain functions, not called by any agent yet. They only read the database.

1. The caller (later the agent wrapper, now `tools_cli` or a test) passes a `Session` and the `customer_id` from the session. The LLM never supplies either.
2. `get_order` and `track_rider` call `find_order_for_customer` (`common.py`): it cleans the id (trim, uppercase) and runs one query with `id` AND `customer_id`. No row (missing or someone else's) returns `ToolError(NOT_FOUND_MESSAGE)`; a blank id returns a different message.
3. `get_order` then loads the order's refunds and builds an `OrderDetail` (items, refunds, money in paise, every datetime made timezone-aware by `as_utc`).
4. `track_rider` checks the status. Not `out_for_delivery` gives a message for that status; no rider gives a message; otherwise `RiderTracking` with `minutes_away = max(1, ceil(minutes until promised_at))`.
5. `list_my_orders` checks the status against `ORDER_STATUSES`, clamps `limit` to 1-20, and returns this customer's orders newest first.
6. `search_help_docs(query, service, topic)` rejects a blank query, calls `retrieve(query, k=4, service=, topic=)` (flow 8) and maps hits to `HelpChunk` (title, source, heading, text). `ValueError` (bad label) and `CollectionNotFoundError` become `ToolError`.
7. `scripts/tools_cli.py <customer_id> <order_id>`: opens a session (flow 2), runs `SET TRANSACTION READ ONLY`, calls `get_order` and `track_rider`, prints both as JSON. A database error prints only the exception class name.

## 10b. Write tools (`swaad/tools/refund_tools.py`, `order_actions.py`, `handoff.py`)

Plain functions, not called by any agent yet. The caller passes `session` and `customer_id` (and `thread_id`, `now`); the LLM supplies only the ids, reason and text. Tools `flush()` and never `commit()`: the caller commits.

1. `evaluate_refund` (shared): checks `reason` against the 4 allowed values, finds the order with `find_order_for_customer` (flow 10), ignores `item_id` unless the reason is missing / wrong item, calls `load_refund_inputs` (order, items, this customer's refunds, `is_premium` from the customer row) and runs the rulebook (flow 9). It returns the order and the `RefundDecision`.
2. `check_refund_eligibility` returns that decision. It writes nothing.
3. `issue_refund` rejects `cancellation`, runs `evaluate_refund` again (it never trusts an earlier check), returns `ToolError(explanation)` if not eligible, otherwise `write_refund`: amount 0 = no row; else a `refunds` row (amount and method from the decision, `needs_human` = `pending_approval`, else `approved`, `decided_by="agent"`, `created_at=now`). `refund_message` words the result.
4. `cancel_order` runs `evaluate_refund` with `cancellation`. Not eligible = `ToolError`. Eligible: `status="cancelled"`, `cancelled_at=now`, then `write_refund` (paid = full total to original payment; COD = no row). Order change and refund row are in one transaction.
5. `create_handoff` trims and checks the text (blank or too long = error), reuses an open handoff of the same thread and customer, otherwise inserts a `handoffs` row (`status="open"`, `order_id` NULL).
6. `scripts/tools_cli.py <customer_id> <order_id> [reason]`: as flow 10 step 7; with a reason it also prints `check_refund_eligibility`, still inside `SET TRANSACTION READ ONLY`.

## 10c. The support agent (`swaad/llm.py`, `swaad/agents/`, `scripts/agent_cli.py`)

Run with `uv run python -m scripts.agent_cli C0007`.

1. `agent_cli` reads the customer id from the command line (this plays the role of the session), calls `get_llm()` and opens a database session (flow 2). `get_llm` reads `GOOGLE_API_KEY` / `LLM_MODEL` (flow 1) and raises `MissingApiKeyError` if one is empty. A customer id that is not in the database stops the script.
2. `build_support_agent(llm, session, customer_id, thread_id)` makes a `ToolContext` (it holds the four hidden values), calls `build_tools` and passes the 8 tools, the model and `SYSTEM_PROMPT` to `create_agent`.
3. Each user line goes to `agent.invoke({"messages": [...]})`. The model answers in text, or asks for a tool with arguments.
4. The agent runs the tool function. Only the LLM-visible arguments come from the model (Pydantic checks them; extra fields are dropped). Our inner function adds `session`, `customer_id`, `thread_id` and `now` and calls the real tool (flows 10 and 10b) through `ToolContext.run`.
5. `run` takes a lock, calls the tool, then: write tool + success = `commit()`; `ToolError` or exception = `rollback()`. The result goes back to the model as JSON text. For `check_refund_eligibility`, `hide_review_reason` first replaces the explanation with "This needs a team member's review." when `needs_human` is true.
6. The model may call more tools (up to 12 steps), then writes the final reply. `reply_text` takes the text of the last message.
7. `agent_cli` prints it and appends the user and assistant texts to its list, which is sent again next turn.
8. (v4-7) `get_llm` builds a Gemini subclass whose `_generate` runs inside `call_with_retries` (`swaad/llm.py`): each request has a 60 s time limit; busy errors (503, 5xx, 408, per-minute 429) get up to 7 tries (about 70 s of waiting), cut connections and timeouts up to 3 tries; a daily-quota 429 and other errors are never retried; no new try starts after 120 s, so one model call waits at most 180 s. Retries are silent.

## 10d. v4 state and receptionist (`swaad/agents/state.py`, `receptionist.py`)

1. `state.py` defines `Intent` (category, order_id hint, sentiment, reason), `SupportState` (the graph's shared notebook), `trace_event(...)` and the six node names.
2. `SupportState.messages` merges with `add_messages`; `trace` merges with `operator.add`, so a node returns only what is new.
3. `receptionist.recent_messages(messages)` keeps the last 4 messages.
4. `classify_message(llm, messages, active_agent)` and `route(intent)` are written (v4-2). The graph's `receptionist` node and conditional edge call them (flow 10g).
5. `SupportState` has 10 fields; v4-5 added `guardrail_retries` and `guardrail_problems`, v4-6 added `pending_approvals`. `pending_refund` is not used.

## 10e. The three specialists (`swaad/agents/specialists.py`) - v4-3

1. `build_tools(ctx, names)` in `tool_wrapper.py` returns only the named tools (all 8 when `names` is None; unknown name = `ValueError`).
2. `ORDER_TOOLS`, `REFUND_TOOLS`, `POLICY_TOOLS` list what each desk may use. Policy has no write tool; refund cannot cancel or track; order cannot refund or hand off.
3. Each prompt is `COMMON_RULES` + the rules of that desk (split from the v3 `SYSTEM_PROMPT`).
4. `build_order_agent`, `build_refund_agent`, `build_policy_agent` (`llm`, `ctx`) call `create_agent` with those tools and prompt. The graph (v4-5, flow 10g) puts them in nodes. The refund desk also has `list_my_orders` and `create_handoff` (SPEC section 8 says the same since v4-7).

## 10f. Guardrails (`swaad/agents/guardrails.py`) - v4-4

1. `collect_facts(messages, customer_id)` walks the thread's messages. Tool results (JSON) give amounts, order ids and refund statuses; help-doc excerpts give printed amounts; the customer's own messages give order ids they typed.
2. `check_reply(reply, facts)` checks money (integer paise), promise phrases, wording while a refund is pending, unknown order ids / other customer ids and the 80-word limit. It masks phone numbers and returns `GuardrailResult(passed, reply, problems)`.
3. The graph's `guardrail_check` node calls it on every desk reply (flow 10g): on a fail, regenerate once with `problems` as the hint, then hand off.

## 10g. The graph (`swaad/agents/graph.py`, `scripts/graph_cli.py`) - v4-5

Run with `uv run python -m scripts.graph_cli C0007` (real Gemini, real DB, memory in PostgreSQL since v5-0; add a thread id as 2nd argument to continue an old chat).

Since v4-6 the graph starts with `check_decisions` (START -> check_decisions -> receptionist) and `guardrail_check` can go to `human_approval` (flow 12). SPEC section 8 shows the picture.

1. `build_graph(llm, session, customer_id, thread_id, checkpointer, lite_llm, now_fn)` makes one `ToolContext`, the 3 desks and the compiled graph. The checkpointer is a `PostgresSaver` (`swaad/agents/memory.py`, schema `swaad_checkpoints`) in real programs and a `MemorySaver` in unit tests; the `thread_id` in the invoke config is the conversation. A graph that paused at an approval survives a restart: build a new graph with a new saver connection and the same `thread_id`, then `Command(resume=...)`. `send_message(graph, config, text)` is the way to give a customer message to a graph that may be paused: a paused refund approval is first resumed with "decide later", a paused cancel question takes the text as its answer.
2. START -> `receptionist` node: `classify_message` reads `chat_only(messages)` (no tool calls or results) plus `active_agent`, returns an `Intent`. The node also writes `customer_id` from the session and resets `guardrail_retries` / `guardrail_problems`.
3. `route(intent)` is the conditional edge: order desk, refund desk, policy desk, `handoff`, `respond_directly` or `refuse`.
4. A desk node runs its agent on the saved messages and returns only the NEW messages, sets `active_agent`, and adds trace events (one per tool call, one "reply drafted").
5. `guardrail_check` runs `collect_facts` + `check_reply` on the last AI message. Passed: phone numbers are masked in place and the graph ends. Failed: the draft is removed (`RemoveMessage`), `guardrail_retries` goes up, `guardrail_problems` is filled.
6. After a failure, the first time the SAME desk runs again. The problems are added as a hint to that one call only (not saved, so they cannot become facts). The second failure goes to `handoff`.
7. `handoff` builds a template summary (category, sentiment, order id hint, problems, the customer's last words), calls `create_handoff` through `ctx.run` (commit / rollback), and answers with the fixed text `HANDOFF_CUSTOMER_TEXT`. If saving fails the customer still gets the fixed text.
8. `respond_directly` and `refuse` answer with fixed texts. Neither calls a model. The three fixed-text nodes go straight to END.
9. Fixed customer texts live as constants at the top of `graph.py` (`GREETING_TEXT`, `OUT_OF_SCOPE_TEXT`, `HANDOFF_CUSTOMER_TEXT`, `RETRY_HINT_TEMPLATE`).
10. `tests/test_graph.py` (17 tests, fake models): every route, the retry, the guardrail handoff, phone masking, memory across two turns, another thread starts empty, `customer_id` from the session.

## 11. Tests

Run with `uv run pytest`.

1. pytest reads `pyproject.toml`. `pythonpath = ["."]` puts the project root on the import path, so `import swaad` and `import scripts` work.
2. `tests/test_config.py` sets `DATABASE_URL` with `monkeypatch` and checks that `Settings` reads it, and that the four v2 switches default to off and read their env vars.
3. `tests/test_models.py` looks at the table definitions only (7 tables, check constraints, a foreign key). It does not connect to PostgreSQL.
4. `tests/test_seed.py` calls `generate_seed_data` once (a module-scoped fixture) and checks the data in memory: counts, statuses, money, heavy customers, the planted order and the big orders. It does not write to the database.
5. `tests/test_help_docs.py` reads the markdown files in `data/help_docs/` and checks the file list, front matter, length and headings.
6. `tests/test_chunking.py` checks the chunker on the real docs (one chunk per heading, unique ids, metadata) and on small made-up texts (long-section overlap, repeated headings, bad front matter, slugs). It needs no model, no database and no Chroma.
7. `tests/test_search.py` tests `to_results`, `format_result` and the missing-index error without a model. Two tests use the real index and skip if `.chroma` is missing.
8. `tests/test_answer.py` tests `build_prompt`, `SYSTEM_PROMPT`, sources, the no-results case and the missing key, all with fakes and no API calls.
9. `tests/test_eval_rag.py` tests the scoring functions and the JSONL loader with plain lists. No model, no Chroma. It also checks that every expected file exists in `data/help_docs/`.
10. `tests/test_retrieval.py` tests `tokenize`, RRF, `bm25_search`, `hybrid_candidates` and `retrieve` with fake chunks and fake vector search. No model, no key, no Chroma.
11. `tests/test_rerank.py` tests `rerank` and `retrieve` with a fake scorer: rerank off equals v1 and never calls the scorer, rerank on asks for 20 candidates and returns 4 in score order, hybrid + rerank caps at 20, and the four eval mode names. No model.
12. `tests/test_metadata_filter.py` tests `build_where`, the Python filter rule, BM25 / hybrid filtering, `retrieve` with the switch off (vector function called exactly as before) and on, the eval `service` field and mode name, and that the label constants match the real help-doc front matter. No model, no key, no Chroma.
13. `tests/test_cli_wiring.py` tests that `answer_question` calls the search function exactly like v1 without a service and passes `service` with one, that `retrieve` is the default, that `retrieve` with the filter off ignores a service, and `split_service_flag` (both flag forms, no flag, bad or missing value). No model, no key, no Chroma.
14. `tests/test_refund_rules.py` has two parts. Part 1 (helpers, input models with naive-datetime rejection, settings defaults) passes. Part 2 tests `check_refund_eligibility` (boundaries, items, cancellation, the 5 limits and their order). No database.
15. `tests/conftest.py` gives the fixture `db_session`: a fresh in-memory SQLite database with the 7 tables and a few rows (C0007, C0008, rider D001, orders O100231-O100233 and O100500), plus `add_order()` and a fixed `NOW`. `tests/test_tools_common.py`, `test_tools_orders.py` and `test_tools_help_docs.py` use it (help-docs tests use a fake `retrieve_fn`). No Postgres, no model, no Gemini.
16. `tests/test_tools_refunds.py` (loader, check, `issue_refund`: double refund, ownership, pending rows, zero amount, messages), `test_tools_cancel.py` (paid, COD, pending, refused statuses, ownership, twice), `test_tools_handoff.py` (row, reuse, limits) and `test_tools_signatures.py` (exact LLM-visible arguments of all 8 tools, no amount / method, `TypeError` on an extra amount). Each write test also proves the tool does not commit (`rollback()` removes the rows). Same in-memory SQLite, no Gemini.
17. `tests/fake_llm.py` is a fake chat model that replays scripted replies (text or tool calls). `tests/test_agent_tools.py` checks the wrapper (hidden arguments, commit after `issue_refund` / `cancel_order`, rollback on `ToolError` and on an exception, read tools never commit, neutral review text). `tests/test_agent_flow.py` runs scripted refund, failed-refund and handoff chats and checks the system prompt. `tests/test_llm.py` checks `get_llm` (missing key, lite fallback) without building a real model. The test database uses `StaticPool` so the agent's worker thread sees the same data.
18. `tests/test_state.py` (Intent validation, reducers, trace shape) passes. `tests/test_receptionist.py` (`recent_messages` passes; `classify_message` uses a fake whose `with_structured_output` returns an `Intent`) and `tests/test_route.py` pass since v4-2.
19. `tests/test_specialists.py` (16 tests, fake LLM): `build_tools(names)`, exact tool list of each desk, no hidden arguments, a desk cannot call a tool it does not own (no refund row, no handoff, order stays `placed`), happy paths, and the prompt split (every v3 rule keyword is in some prompt).
20. `tests/test_guardrails.py` (58 tests, no network, no database): integer money parsing, facts from real result models, each promise and pending phrase, the negation window, ids, phone masking and the 80-word limit. A source scan checks the file has no decimal-number type.
21. v4-7: `tests/test_llm.py` checks `call_with_retries` and `classify_error` with fake errors, a fake clock and no real waiting (busy budget, connection budget, daily quota, deadline, cause chain), and that `bind_tools` / `with_structured_output` still work and retry. Test total after v4-7: 609.
22. v4-6: `tests/test_approvals.py` (12): `resolve_refund` (approve, reject, amount and method unchanged, decided / agent-approved / unknown rows refused, naive clock refused), the 8 tool names are unchanged and the tool / desk modules never import `approvals`. `tests/test_cancel_confirmation.py` (24): the model calls `cancel_order` with no question and the graph still pauses (order stays `placed`); yes cancels and writes the refund; no leaves everything; a preparing or someone else's order gets no question; `is_yes` word tables. `tests/test_approval_graph.py` (9): big refund pauses with the payload, approve / reject / decide-later, a decision made elsewhere is told once at the next message, no notice while still pending, automatic refund never pauses, a cancel with a pending refund pauses twice (customer yes, then human), the notice texts pass `check_reply`. `tests/test_approval_cli.py` (5): the dev admin prompt and reply printing. All use the fake LLM, in-memory SQLite and `MemorySaver`.

## 12. Approval and cancel confirmation (v4-6)

1. **Cancel:** the customer says "cancel O100433". The order desk calls `cancel_order`. The tool wrapper looks (read only): if the order cannot be cancelled you get the normal error and no question. Otherwise it calls `interrupt(...)` and the graph stops; nothing is written. `graph_cli` shows "Cancel order O100433? Reply yes or no." Your next line goes through `is_yes()` (code, strict word list) and the graph resumes with `{"confirmed": True/False}`. Only True runs `cancel_order`.
2. **Big refund:** `issue_refund` writes a `pending_approval` row (agent). The desk replies "needs a review". After the guardrail passes, `human_approval` calls `interrupt` with the refund facts. The chat program shows the customer's reply, then the dev admin line. `a` / `r` resumes with `{"approved": ..., "note": ...}`; `resolve_refund` sets `approved` / `rejected` + `decided_by="human"` and the customer gets one fixed sentence. Enter = later: the id waits in `pending_approvals`.
3. **Other program (v4-6, before v5-1):** `approve_cli approve 17 "note"` changed only the row. At the customer's next message `check_decisions` sees the row is decided and says it once, then handles the new message.

4. **Since v5-1 (`decide_refund`, `swaad/agents/approval_flow.py`):** `approve_cli approve 17 "note"` calls `decide_refund`. It reads refund 17 (must be `pending_approval`), then its `thread_id` (written by `issue_refund` / `cancel_order` from the session). With a thread it builds the graph for the refund's customer with a model that is never called, and asks the saver whether that thread is paused at `refund_approval` for refund 17 with the same saved customer. Yes: `Command(resume={"approved", "note"})`, and the `human_approval` node (flow 10g) runs `resolve_refund` and saves the notice sentence in the chat. No (no thread, chat not paused, paused at another refund, other customer): only `resolve_refund` + commit, and `check_decisions` tells the customer at the next message. The program prints which of the two happened.
5. **Opening a chat later:** `graph_cli C0007 <thread>` calls `check_old_thread` (the thread must exist and hold customer C0007, else the one refusal line), prints "Continuing thread ..." and the last 4 chat messages (so the customer sees the notice that was saved while away), then `chat_loop` runs as usual.

## 13. graph_cli structure (v5-1)

`main()` -> `parse_args` (customer, optional thread) -> `get_llm` x2 -> `get_session` + `postgres_saver()` -> customer must exist -> thread id = the given one or `cli-<8 hex>` -> `build_graph(..., saver)` -> for a given thread: `saved_state`, `check_old_thread`, `show_context` -> `chat_loop(graph, session, config, customer_id, saved)`. `chat_loop` reads lines, calls `send_message` (copes with a paused thread), handles the cancel question and the dev admin line, prints only new replies and trace events. `tests/test_graph_cli.py` runs `main()` itself with fakes (v5-1).

## 14. The API (`swaad/api/main.py`, v5-2)

Every route opens ONE session and ONE saver (`resources()`), and closes them at the end.
1. `POST /chat {customer_id, message, thread_id?}`: Pydantic cleans the input (422 if bad) -> `get_llm` x2 (no key = 503) -> customer must exist (404) -> with a `thread_id`: `own_thread_state` (the thread must exist and hold this customer, else the one 404 refusal; nothing is created) -> without one: new `api-<8 hex>` -> `thread_guard` (the lock of that thread, busy = 409) -> build the graph, remember the old message ids and the old trace length -> `send_message` (copes with a paused thread) -> keep only the replies and trace events that are new -> answer. If the graph paused, `pending_approval` (refund) or `awaiting_confirmation` (the cancel question is added to `reply`). Any error in the run: rollback, 502 with the class name only.
2. `GET /threads/{id}?customer_id=`: the same owner check, then the saved messages (`chat_only`), the whole trace and the pause kind. A graph with `UnusedChatModel` reads it.
3. `POST /approvals/{thread_id}`: find this thread's `pending_approval` refunds (none = 404; more than one and no `refund_id` = 409) -> the thread's lock (busy = 409) -> `decide_refund` (wakes the paused chat with no model call, or changes only the row) -> `DecisionOutcome`.
4. `GET /approvals`, `GET /handoffs`, `GET /health`: plain reads, no model, no key.

## 15. The conversation eval (`evals/`, v5-3 scripted, v5-5 more cases and `--real`)

Run with `uv run python -m evals.run --suite smoke`.
1. `main` reads `--suite` and `--limit`, `load_cases` reads `evals/conversations.jsonl` (a bad line gives its line number) and `select_suite` picks the cases (smoke = cases marked smoke; full = all).
2. `build_template` makes one in-memory SQLite database: tables, then `generate_seed_data(EVAL_NOW)` (fixed seed, fixed time).
3. For each case `run_case` calls `observe_case`: a private copy (`open_case_database`), then `apply_setup` (v5-5: `setup.delay_seconds` moves a delivery time, `prior_refunds` adds earlier refunds); it notes which refund and handoff rows already exist. A case with `help_docs` patches `search_help_docs` for that case only (`help_docs_for`), so no Chroma is needed.
4. `build_models` turns the case into one scripted desk model (`ScriptedChatModel`: tool calls and replies in order, all turns) and one scripted receptionist (the intents in order).
5. `build_graph` (the real graph, the real tools, `now_fn` = EVAL_NOW, a `MemorySaver`) gets each `say` through `send_message`. A tool the fake model calls with wrong or extra arguments goes through the same schema, ownership and rules as in real life.
6. After the last turn: the new refund rows (with their method), new handoff rows, the last node and the FIRST routed node in the trace, and the joined replies become an `Observed`. `judge_case` compares it with `expect` (refund = exactly the expected row or none; handoff both ways; agent; forbidden and required text).
7. Any exception (also a script that is too short) turns that one case red (`CaseResult.crashed`, class name only); the run goes on.
8. `summarize` makes the `Scorecard`, `format_scorecard` prints it (routing accuracy and reply quality are shown as "real model only"), `write_results` saves the JSON (`_scripted.json` for smoke, `_scripted_full.json` for full), the exit code is 0 for green and 1 for red.

`--real` (v5-5, `evals/real.py`; the models are real Gemini, everything else is the same):
9. `real_main` takes the cases tagged `real_ok`, reads every earlier `*_real.json` (unless `--again`) and drops the cases already finished; `--limit N` keeps the first N of the rest.
10. It prints the plan and the ESTIMATE of requests (1 per message + the scripted desk steps). Above `--max-requests` it refuses; without `--yes` it stops here (exit 2). Nothing has called a model so far.
11. With `--yes`, per case: wait `--delay` seconds (not before the first), `models_for(case)` (the real `get_llm("main")` and `get_llm("lite")`, built once), then `observe_case` with only `say` (the script is ignored), then `judge_real` (routing = first routed node against `route()` of the scripted intent; reply rules = `must_not_contain`).
12. After EVERY case `save_progress` rewrites `YYYY-MM-DD_real.json`. A missing key prints one clear line and stops (exit 2). A daily-quota 429 (`classify_error`) stops the loop at once (exit 2); any other exception saves the case as `error` (class name only) and goes on.
13. At the end the scorecard (cases finished, routing accuracy, reply rules, "reply quality: not measured", "a small sample, not a benchmark") is printed; exit 1 if a finished case was judged wrong, 2 if the run was stopped or a case errored, else 0.

## 16. The UI (`ui/`, v5-4)

Two terminals: the API (`uvicorn swaad.api.main:app`) and the UI (`streamlit run ui/app.py`). Streamlit runs the page file again from the top on every click; what must stay is in `st.session_state`.
0. **Entry** (`ui/app.py`): add the project root to `sys.path`, `set_page_config` (tab title, icon), the sidebar switch "Developer view" (`st.session_state.developer_view`, off by default), then `st.navigation`: only the chat page, plus Admin when the switch is on. What to show comes from the plain function `views_for(developer_view)` in `ui/content.py`.
1. **Start of a run** (`ui/views/customer_chat.py`): make `SupportApi` once (`make_api`: httpx client for `http://127.0.0.1:8000`), load `GET /customers` once (an `ApiError` is one red box and `st.stop()`).
2. **Sidebar:** "New conversation" always. In the Developer view also the dropdown "Demo customer (developer only)" with a caption that it is not real authentication. The chosen customer is kept in the plain key `st.session_state.active_customer_id` (default `DEMO_CUSTOMER_ID` = C0007), so the customer view keeps it after the switch goes off. Changing the dropdown calls `pick_customer` (sets the key, `reset_chat`). The "Suggested questions" are drawn in the chat column while the chat is empty: 2 for C0007 in the customer view, 5 in the Developer view (`start_example`: reset, set `active_customer_id`, queue the text in `to_send`).
3. **Sending:** the chat box or a Yes/No/example button puts a text in `to_send`; `send()` checks 1 to 1000 characters (`message_problem`), shows the text, calls `SupportApi.chat(customer, text, thread_id)`, then keeps `thread_id`, the reply, the new trace events and the two flags. A saved chat can be reopened: `load_thread(thread_id)` (used by "Check for an update" and by a click in "Your conversations") reads `GET /threads/{id}`; when `awaiting_confirmation` it also shows `question` (the cancel question is not a saved message). The list itself comes from `GET /threads?customer_id=` (`own_thread_rows`: the newest 500 saved steps, kept only when the latest saved state has this `customer_id` and a customer message) and is re-read only when `threads_stale` is set (after a send, a reopen, a new conversation or a changed demo customer), drawn after the send so a new chat shows in the same run. An `ApiError` is kept in `st.session_state.error` and drawn through `error_text_for(exc, developer_view)`: the real text in the Developer view; in the customer view one plain sentence (a busy chat, status 409, has its own); "message too long" is the same in both. Nothing is retried.
4. **Drawing:** a static greeting "Hi {name}, how can I help?" (drawn by the page on every run; never in `messages`, never sent to the API), chat messages, the error, then the pause UI (`pending_approval`: notice + "Check for an update" which re-reads `GET /threads`; `awaiting_confirmation`: Yes / No), and, only in the Developer view, the right column "Agent activity" (the trace). The trace is always collected; switching the view does not reset the chat.
5. **`SupportApi._call`** (`ui/api_client.py`): send -> timeout / connection error to an `ApiError` with a fixed sentence -> 422 fixed sentence -> other 4xx/5xx: the server's `detail` when it is a string, else a fallback -> the body is checked with Pydantic (`TypeAdapter`), a bad shape is "Unexpected answer".
6. **Admin page** (`ui/views/admin.py`, only in the Developer view): load `/approvals` and `/handoffs`; per refund a note box and Approve / Reject -> `decide(thread_id, refund_id, approved, note)` -> the result sentence is saved in `admin_message` -> `st.rerun()` shows it above the reloaded lists.
7. **Tests:** `tests/test_ui_client.py` runs `SupportApi` against the real API with fakes (TestClient); `tests/test_ui_pages.py` draws the pages with Streamlit's `AppTest` and a fake API object.

## 17. The MCP server (`swaad/mcp_server/server.py`, v6-0b) - BUILT (5 read-only tools; `issue_refund` is v6-1)

Path of one tool call (SPEC section 14). Checked by tests/test_mcp_server.py; not yet tried with a real client (v6-0c):
1. A client (Claude Desktop / Claude Code) starts `python -m swaad.mcp_server.server --customer C0007` as a child process and talks over stdin/stdout. Nothing may be printed to stdout except the protocol; logs go to stderr.
2. At startup the server checks the customer id in the database (unknown = exit with a message) and makes one `thread_id` (`mcp-<8 hex>`). The customer id never comes from the client.
3. The client lists the tools (5, none has `customer_id`) and calls one, for example `check_refund_eligibility(order_id, reason)`.
4. `run_tool` opens one `Session` and one `ToolContext` for this call (the SDK runs sync tools in worker threads, so two calls can overlap), runs the same function as the agent through `ToolContext.run` (no exception text; a down database is the generic sentence), closes the session and returns the JSON text. `search_help_docs` imports Chroma and the embedding model inside its first call only (`swaad/tools/help_docs.py`); importing the server takes about 3 s.
5. `main()` order: log to stderr, read `--customer` or `SWAAD_MCP_CUSTOMER_ID`, clean the id, `check_customer` (unknown id or no database = exit with a message), `build_server`, `server.run("stdio")`.
6. `issue_refund` (v6-1) would work the same way; a refund that needs a human becomes a `pending_approval` row, decided in the Admin page. `cancel_order` is not exposed on purpose.

## 18. Before the push (v7-1, no code)

Checks run before the repository goes to GitHub (all read-only, on tracked files and history; `.env` is never opened):
1. Tracked files: no `.env`, `.chroma`, `.venv`, database files or keys (`git ls-files`).
2. History: `.env` was never added; no key patterns (`AIza`, `sk-`, `ghp_`, private keys) in any added line; no real database password (only `CHANGE_ME`).
3. Personal data: the only personal path is `C:\Users\HP` in the Claude Desktop example in NOTES.md (to be made generic in the README); the name and email are in the git author fields of all 54 commits (that is public once pushed).
4. `.gitignore` covers `.env`, `.venv/`, `.chroma/`, `.claude/`, `docs/private/`, `*.sqlite`, `*.db`, `.streamlit/secrets.toml`, `.github/modernize/`.

## 19. CI (`.github/workflows/ci.yml`, v7-2)

On every push or pull request to `main` (and by the "Run workflow" button) GitHub starts a clean ubuntu machine:
1. `actions/checkout` copies the code. No `.env`, no `.chroma`, no models, no secrets (token is read-only).
2. `uv sync --frozen` installs exactly what `uv.lock` says; Python 3.12.
3. `pytest -m "not needs_postgres and not needs_models"` runs 824 tests. The 8 tests marked `needs_postgres` (6) or `needs_models` (2) are deselected and stay on the laptop. `DATABASE_URL` is a dummy: no selected test connects to it.
4. Red = a rule or a guardrail broke (shown in v7-2 by setting the refund cap to 99999999: 39 tests failed).

## 20. README and diagram (v7-3, docs only)

1. `README.md` is for a stranger. Its "Run it on Windows" steps follow the real order of the code: `create_db.sql` (creates the role and database) -> `.env` -> `seed_db` (tables and data) -> `ingest_docs` (Chroma index) -> `uvicorn swaad.api.main:app` -> `streamlit run ui/app.py` (the UI calls the API through `API_URL`).
2. The numbers in its "Evaluation" table are copied by hand: scripted eval from `evals/results/2026-12-26_scripted_full.json`, RAG eval from NOTES, test counts from `pytest --collect-only`.
3. `docs/architecture.md` holds the same mermaid diagram, drawn from the nodes and edges in `swaad/agents/graph.py` (retry goes back to the same desk, a second failure goes to handoff).
4. Image line (`docs/img/chat.png`) and CI badge are comments until v7-4 and the first green CI run.
