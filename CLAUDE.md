# Swaad Support AI — rules for Claude Code

## What this is
Swaad Support AI is a multi-agent customer support system for "Swaad", a fictional Indian food and grocery delivery app.
It is a local portfolio project that runs on one Windows laptop. All data is synthetic.
Full spec: `SPEC.md` (single source of truth). Session log: `NOTES.md`.

## Big picture (details in SPEC.md)
- A receptionist agent routes each customer message to a specialist: order agent, refund agent, policy agent (RAG over help docs) or human handoff. Every reply passes a guardrail check.
- The LLM picks which rule applies; code decides the amount (SPEC section 6).
- `customer_id` comes from the session, never from the LLM.
- Docs explain, code decides: the help docs state the same rules as the code.
- Money is integer paise, never float.
- Versions v0-v7 are built in order (SPEC section 16). Each session builds one feature, named like `v1-1-ingest`.

## Current version
**v6 — MCP server (SPEC section 14), branch `work-v6`. v5 is finished (tag v5 on b0ed30b, merged into main on 26 Dec) and v4 is tagged (f56b06d).**
Build ONLY v6, in these sessions: v6-0a docs (done), v6-0b server with 5 read-only tools (`list_my_orders`, `get_order`, `track_rider`, `check_refund_eligibility`, `search_help_docs`) and tests with an in-memory client, v6-0c hand test with Claude Code / Claude Desktop, v6-1 `issue_refund`. The customer is fixed when the server starts (`--customer` or `SWAAD_MCP_CUSTOMER_ID`); no tool takes `customer_id`. No `print()` in the server (stdout is the protocol, logs to stderr); `search_help_docs` loads Chroma and the embedding model lazily. `cancel_order` over MCP is left out on purpose and Langfuse is cut; GitHub Actions is v7. v6-0b is built (not committed yet): `swaad/mcp_server/server.py`, `tests/test_mcp_server.py`, and `swaad/tools/help_docs.py` now imports the search code lazily; `mcp` 2.4.1 is installed (names in SPEC section 14: `MCPServer`, `add_tool`, `Client`; 831 tests pass). Next: v6-0c (hand test with a real client), then v6-1 `issue_refund`. No real Gemini, no `POST /chat`, no `evals --real` in v6 sessions.
Older text, kept for the record: v5 was "PostgresSaver memory (v5-0), conversation evals, FastAPI, Streamlit UI (SPEC sections 11, 12, 13 and 15)". v5-0 (PostgresSaver, `swaad/agents/memory.py`) and v5-1 (graph_cli fixed, `refunds.thread_id`, `decide_refund` in `swaad/agents/approval_flow.py`, `approve_cli` resumes the paused chat) are built. v5-2 (the API, `swaad/api/`), v5-3 (scripted conversation eval, `evals/`), v5-4 (Streamlit UI, `ui/`, plus `GET /customers`) and v5-5 (30 scripted cases, `--real` mode) are built. Order from here: the README (v7 content), after you validate the UI by hand and decide when to run `--real --yes` yourself (it spends the daily Gemini quota; Claude never runs it).
The v4 graph exists and is reused (`swaad/agents/graph.py`, `receptionist.py`, `specialists.py`, `guardrails.py`, `confirm.py`, `swaad/approvals.py`), together with the v3 tools and rulebook (`swaad/rules`, `swaad/tools`). `support_agent.py` and `agent_cli` are the old single agent.
Tags v4 (f56b06d) and v5 (b0ed30b) are set by me; the v4 real-Gemini checks passed on 26 Dec on `gemini-3.5-flash-lite` (`gemini-3.8-flash` returned 504).
If a task seems to need a later-version feature, stop and ask me.

## Environment
- Windows 11, PowerShell in the VS Code terminal. Give PowerShell commands, never bash.
- Python 3.12 managed by uv. Run code with `uv run ...`, add packages with `uv add ...`. Never use pip.
- PostgreSQL 19 installed locally (matches SPEC).
- Use `pathlib` for all file paths.

## About me
- Beginner in Python, comfortable with SQL, new to Git and pytest.
- Keep code simple. Add short comments on non-obvious lines.
- After creating each new file, explain it in 2–3 plain-language lines.

## Workflow rules
- Show a short plan before writing code, then wait for my OK.
- "TODO for me" functions: write the signature, docstring and tests; the body is
  `raise NotImplementedError("TODO: <name>")`. Never write the body yourself, even if tests fail.
- Ask before adding any dependency not listed in SPEC section 3.
- Secrets only in `.env`. Never put secrets in code. Never print, read aloud or commit `.env`.
- Type hints everywhere. Pydantic for all data crossing a boundary.
- Money is integer paise, never float.
- End every version with a validation step: exact PowerShell commands and the expected output.
- At the end of each session, update NOTES.md, flow.md and bugs.md.
- Before starting a new version, show me the eval baseline to beat.
- Do not run `git commit` or `git push`. I commit myself.

## Progress
- v0 and v1 complete (tags v0, v1). v1: chunking, ingestion, vector search (top 4), RAG answer with Gemini, RAG eval baseline 17 questions: hit@4 100%, rank-1 82%, MRR 0.887.
- v2 complete. Hybrid, rerank and a service/topic metadata filter are built behind switches (`retrieve()`); `answer_question`, `ask_cli` and `search_cli` use it, with `--service`. Eval MRR: vector 0.887, hybrid 0.833, rerank 0.804, filter 0.941 (9 questions with a service), hybrid/rerank + filter 0.892 / 0.824. Defaults: HYBRID_SEARCH, RERANK, QUERY_REWRITE off; METADATA_FILTER on. Query rewriting and the "I don't know" threshold are deferred (NOTES.md, "Deferred from v2"). Full table in NOTES.md.
- Baseline to beat: retrieval MRR 0.941 with the service filter, 0.892 without (hit@4 100%, rank-1 15/17 and 14/17). To reproduce the unfiltered number set `METADATA_FILTER=false`.
- v3 complete (v3-1 to v3-6). Rulebook `check_refund_eligibility` (5 limits), 8 tools (4 read, 4 write), single tool-calling agent (`create_agent`, Gemini), `agent_cli`. Help docs and SPEC section 6 now match the code (COD refunds go to the wallet; no late refund until delivered; abuse = 3 or more refunds already in 30 days). 389 tests pass. RAG eval after the doc edits (49 chunks): filtered MRR 0.941, unfiltered 0.892. Known limits in NOTES.md ("Known limits of v3").
- v4 built (v4-1 to v4-7; commits v4-5 0e9fb9c, v4-6 ddca4c1, v4-6b 2138a64, wrap-up v4-7: docs 04bf055 + a code fix for timeouts and dropped connections f56b06d). Receptionist (lite model, last 4 messages), 3 desks with own tools, code-only guardrails (retry once, then handoff), cancel confirmation by `interrupt` in the tool, refund approval node + `approve_cli`, `graph_cli`, model time limit and retries (60 s per request). Memory is `MemorySaver` (RAM). 609 tests pass. **Tag v4 pending (goes on f56b06d, the LAST v4-7 commit, set by me on main)** after the real-Gemini checks (NOTES.md "v4 validation"). SPEC sections 8, 11 and 16 match the code. Known limits: NOTES.md "Known limits of v4".
- Baseline to show before v5 work: RAG eval filtered MRR 0.941, unfiltered 0.892 (hit@4 100%). No conversation eval exists yet; v5 creates it.
- v5-0 built (commit d89ea83): PostgresSaver in schema `swaad_checkpoints`, strict state-type allow-list, `send_message` for paused threads; 619 tests pass. (Its report said `graph_cli` continued old threads; that was wrong, see v5-1.)
- v5-1 built: stage A (commit 0563ab9) fixed `graph_cli` (it could not run; `tests/test_graph_cli.py` now runs `main()`: new chat, continue a thread with the last 4 messages shown, one refusal text for an unknown or foreign thread). Stage B (not committed yet): nullable `refunds.thread_id` (reseed the database), `decide_refund` resumes the paused chat or changes only the row, `approve_cli` uses it (no Gemini key needed), SPEC sections 3, 4, 11 updated; 658 tests pass. Next: v5-2 API, v5-3 scripted conversation eval (the real model is limited to about 20 requests a day), v5-4 UI, then the README. Deferred: trim to 20 messages, customer-context summary, query rewriting, `decision_note` column, a lock per thread.
- v5-2 built (not committed yet): `swaad/api/` with the 6 routes of SPEC section 12, a lock per thread (409 when busy), one session and one saver per request, one refusal text for unknown or foreign threads, `awaiting_confirmation` for the cancel question; `POST /approvals/{thread_id}` uses `decide_refund`. 684 tests pass. `fastapi`, `uvicorn` and `httpx` (dev) added by me. Known limits: NOTES.md "Known limits of v5-2". Next: v5-3 scripted conversation eval.
- v5-2 committed as cc7fead.
- v5-3 committed as 1b6c5b0. Details:  `evals/` (`python -m evals.run --suite smoke|full [--limit N]`): 15 smoke cases (8 plain + 7 attacks) with a scripted fake model, fixed seed and clock (`EVAL_NOW`), a private SQLite copy per case, scorecard with exact paise, wrong-refund count (must be 0), handoff, agent, reply rules and attack pass rate; routing accuracy and reply quality are "real model only" (not measured). Baseline `evals/results/2026-12-26_scripted.json` (15/15, 0 wrong refunds, 7/7 attacks). Deliberate break checked (cap and abuse limit turn it red, exit 1). 717 tests pass. `full` equals smoke until the other 15 cases are written; the `--real` mode is designed in NOTES.md, not built. No `uv add`. Next: v5-4 UI, then the README.
- v5-4 built (not committed yet): `ui/` (entry `app.py`, pages `views/customer_chat.py` and `views/admin.py`, plain-Python `api_client.py` with `SupportApi` over httpx and `content.py`), new route `GET /customers` (id, name, city, premium). The UI only calls the API and does not import the graph. `streamlit` and `httpx` (now a normal dependency) added by me. 775 tests pass (39 client, 16 AppTest page tests, 3 for /customers). Visual polish done (router `ui/app.py`, pages in `ui/views/`, one-line banner, `.streamlit/config.toml`; looks only). 784 tests pass. Known limits: NOTES.md "Known limits of v5-4". Next: the README.
- v5-4 committed as fe5b146; v5-4b (agent activity panel, layout fix) committed as 3840a40.
- v5-5 built (not committed yet): `evals/conversations.jsonl` has 30 cases (`--suite full`: 30/30, 0 wrong refunds, attacks 10/10; smoke stays 15 and its baseline `2026-12-26_scripted.json` is unchanged; the full run saves `YYYY-MM-DD_scripted_full.json`). New optional case fields `setup.delay_seconds`, `help_docs`, `expect.refund_method`. `--real` (`evals/real.py`): 6 `real_ok` cases, routing accuracy + reply rules (`must_not_contain`) only, prints an ESTIMATE of requests and needs `--yes`, stops at the first daily-quota 429, saves `evals/results/YYYY-MM-DD_real.json` after every case and skips finished cases on later days. NOT run with real Gemini. No `uv add`, no change to `swaad/`. 810 tests pass. Known limits: NOTES.md "Known limits of v5-5". Next: the README.
