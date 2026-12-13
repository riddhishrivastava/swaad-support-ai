# Swaad Support AI — rules for Claude Code

## What this is
Local portfolio project: multi-agent customer support for a fictional food delivery app.
Full spec: `SPEC.md`. Read the sections named in my prompt before planning.

## Current version
**v0 — Setup: project skeleton, local Postgres, schema, seed data, help docs (SPEC sections 2–5).**
Build ONLY this version. No code or files for later versions (no RAG, agents, tools, API, UI).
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
- Do not run `git commit` or `git push`. I commit myself.

## Progress
- v0: skeleton done (commit 9118cee). Next: config.py, database, seed data, help docs.