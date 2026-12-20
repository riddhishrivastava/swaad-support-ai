# Bugs

**Rule:** log every new bug here when it is fixed.

| Date | Session | Bug | Cause | Fix | Lesson |
|---|---|---|---|---|---|
| — | v0-1 | pytest could not import `swaad` | `uv init --bare` does not install the project as a package, so `swaad` was not on the import path | Added `pythonpath = ["."]` to `[tool.pytest.ini_options]` in `pyproject.toml` | A bare uv project is not installed. Tell pytest where the project root is. |
| — | v0-3 | Scenario counts added up to 999, not 1000 | The `on_time` count was one too low | Corrected the `on_time` count and added an `assert` that the counts sum to `NUM_ORDERS` | Add an assert for totals that must match, so a miscount fails at once. |
| — | v0-3 | 217 orders over Rs 1,000 instead of exactly 3 | Random items and quantities pushed many normal orders over the limit | Added `trim_to_cap` to shrink normal orders to a subtotal of Rs 950 or less | Check the seed data against the SPEC numbers, not only the row counts. |
| — | v0-3 | SQLAlchemy `.tuples()` deprecation warnings | The code used `.tuples()`, which is deprecated | Removed `.tuples()` | Read warnings in the test output. They are cheap to fix early. |
| — | v1-2b | Sources listed every retrieved file, even when the answer said it could not find the information | `answer_question` built sources from all retrieved chunks, not the ones the answer used | Gemini now returns structured output with `used_excerpts`; sources come only from those numbers (out-of-range ignored; "could not find" gives none) | Cite what was used, not what was retrieved. |
| — | v1-2b | `gemini-3.8-flash` ignores `temperature=0`, so answers are not fully repeatable | The model does not support the temperature setting and a warning is shown | Accepted. The warning is harmless; `temperature=0` stays in the code with a comment | Do not rely on exact repeatable output from the LLM in tests; tests use a fake LLM. |
| 2026-12-20 | v3-3 | (no bugs this session) | | | |
| 2026-12-19 | v2-1 | Hybrid search ranked worse than vector only (hit@4 88%, rank-1 53%, MRR 0.667 vs 100% / 82% / 0.887) | BM25 gave points for common words (the, it, do, you) and could not match word endings (city vs cities); RRF counts rank only, so BM25's weak guesses outvoted the vector's good ones | `tokenize` now drops common words (incl. get, got) and strips word endings, same for chunks and query. After: hit@4 100%, rank-1 76%, MRR 0.833 (tuned on the same 17 questions) | Look at the actual matched words per result before blaming the algorithm. Clean text the same way on both sides. |
