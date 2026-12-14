# Swaad Support AI — rules for Claude Code

## What this is
Local portfolio project: a multi-agent customer support system for "Swaad", a fictional Indian food and grocery delivery app. All data is synthetic.
Full spec: `SPEC.md` (single source of truth). Session log: `NOTES.md`.

## Big picture (details in SPEC.md)
- A receptionist agent routes each customer message to a specialist: order agent, refund agent, policy agent (RAG over help docs) or human handoff. Every reply passes a guardrail check.
- Core principle: the LLM decides WHICH rule applies; Python code decides the amounts (SPEC section 6). The customer id comes from the session, never from the LLM.
- Versions v0-v7 are built in order (SPEC section 16). Each session builds one feature, named like `v1-1-ingest`.

## Current version
**v1 — RAG basics: ingestion, basic vector search, CLI Q&A, RAG eval (SPEC section 9 "basic", section 15 "rag").**
Build ONLY this version. No hybrid search, reranking, query rewriting or metadata filters (v2); no business rules, tools or agents (v3+); no API or UI.
If a task seems to need a later-version feature, stop and ask me.
v0 is done (see NOTES.md).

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
- Do not run `git commit` or `git push`. I commit myself.

## Progress
- v0: skeleton, config, database, models, seed data done. Next: the 12 help docs.