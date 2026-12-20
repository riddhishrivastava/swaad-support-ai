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
**v4 — Multi-agent graph, guardrails, human approval, memory (SPEC sections 8, 10 and 11).**
Build ONLY this version. No API, UI, MCP server or conversation evals (v5+).
The v3 tools, rulebook and single agent exist and are reused (`swaad/rules`, `swaad/tools`, `swaad/agents/support_agent.py`).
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
- Next: v4.
