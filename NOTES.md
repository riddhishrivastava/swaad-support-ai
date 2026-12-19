# Build notes

| Session | What was built | Last commit |
|---|---|---|
| v0-1-setup-config-db | tools, skeleton, config.py + test, swaad database and user | 18b854f |
| v0-2-db-models | 7 SQLAlchemy models, session.py, model tests | 32ecd88 |
| v0-3-seed-data | seed script (1,000 orders, planted O100231), seed tests | de4c5c5 |
| v0-4-help-docs | 12 help documents, structure tests, open question for v3 | af3de91  |
| v1-0-project-context | CLAUDE.md updated for v1, flow.md and bugs.md created | 9fe7202 |
| v1-1-ingest | chunking.py, ingest_docs.py, embedding_model setting, chunking tests (48 chunks in Chroma) |915ac16|
| v1-2-search-cli | constants.py, search.py + search_cli.py (vector search), answer.py + ask_cli.py (Gemini RAG answer, cites only used excerpts), google_api_key and llm_model settings, langchain-google-genai added | 2a a3d2ae4, 2b 63ed377, 2c e31fa2a |
| v1-3-rag-eval | evals/rag_questions.jsonl (17 questions), scripts/eval_rag.py (hit rate@4, rank-1 rate, MRR), tests/test_eval_rag.py, baseline recorded | 595411a, 9b5e4cd |
| v1-4-wrap-up | CLAUDE.md updated for v2 (scope, progress, baseline rule), NOTES.md row |a4d02dc|
| v2-1-config-and-hybrid | 4 switches in Settings, rank-bm25 added, swaad/rag/retrieval.py (BM25 + RRF), eval `--hybrid` flag, tests/test_retrieval.py | 006ce53, 89d51b9 |
| v2-2-rerank | swaad/rag/rerank.py (cross-encoder), `rerank` + `scorer` arguments in `retrieve()`, `rerank_score` on `SearchResult`, `rerank_model` setting, eval `--rerank` flag and mode line, tests/test_rerank.py | 73d6351 |
| v2-3-metadata-filter | optional `service` / `topic` filter in `search()` (`build_where`) and `retrieve()` (BM25 side: `chunk_matches`, `filter_chunks`), label constants in constants.py, `metadata_filter` switch used, optional `service` per eval question (9 of 17), eval `--filter` flag, tests/test_metadata_filter.py | |

## Decisions in v2

- The metadata filter (later session) takes an explicit optional `service` / `topic` argument. No guessing from the question.
- v2 is split into sessions: v2-1 config + hybrid, then rerank, query rewrite and metadata filter in later sessions.
- v2-1: `search.py` is untouched. New `retrieve(query, k, hybrid=None)` in `retrieval.py` is the entry point; off = plain v1 `search()`. Only `eval_rag.py` uses it so far; `answer.py` and `search_cli.py` still call `search()`.
- BM25 runs over the 48 chunks read back from Chroma (no second chunking). Tokenizer: lowercase `\w+` split. Chunks with BM25 score 0 are dropped.
- RRF constant k=60. Chunks are matched by text (SearchResult has no id). Fused score is the RRF score, not comparable to the cosine score.
- First hybrid run (before the word-cleaning fix), top 4, 17 questions: hit@4 88%, rank-1 53%, MRR 0.667 (misses rag005, rag017). Worse than the vector baseline: hit@4 100%, rank-1 82%, MRR 0.887 (reproduced with the switch off). Expected to be fixed by the reranker, which takes all 20 candidates; compare hybrid + rerank, not hybrid alone. HYBRID_SEARCH stays off by default.
- Why it was worse (checked on rag005, rag017, rag001): BM25 gave points for common words ("the", "it", "do", "you", "with") and for missing word endings ("city" vs "cities"), so wrong chunks scored well. RRF counts only rank, not confidence, so BM25's weak rank 1 voted as loudly as the vector's strong rank 1.
- Fix in `tokenize` (same function for chunks and question, no new package): (1) drop common words (hand-written `STOP_WORDS`, includes "get" and "got"); (2) crude `stem`: ies->y, then strip ing / ed / es / s (keeps at least 3 letters).
- Measured on the 17 questions (top 4):

  | Mode | hit@4 | rank-1 | MRR | Misses |
  |---|---|---|---|---|
  | Vector only (v1 baseline, switch off) | 17/17 | 14/17 | 0.887 | none |
  | Hybrid, before fix | 15/17 | 9/17 | 0.667 | rag005, rag017 |
  | Hybrid, after fix | 17/17 | 13/17 | 0.833 | none |

  Caveat: the word list and stemmer were chosen by looking at these same 17 questions, so the "after" numbers are optimistic. Hybrid alone is still below the vector baseline (MRR 0.833 vs 0.887); the 17 questions are mostly paraphrases, which suit vectors. Hybrid is judged fairly only together with the reranker (next session). Idea: add a few exact-term questions to the eval.
- Not done (decided): weighting the lists (vector 2:1) gave about +0.025 MRR in an in-memory test only after the word fix; skipped. Lines "Chunks with BM25 score 0 are dropped" still apply.

## Decisions in v2-2

- Model: `cross-encoder/ms-marco-MiniLM-L-6-v2` (SPEC), setting `rerank_model` / `RERANK_MODEL` (already in `.env.example`). About 22M parameters, 88 MB on disk, runs on CPU, downloads from Hugging Face on the first run only. Loaded once per process (`lru_cache`).
- `retrieve(query, k, hybrid=None, rerank=None, ...)`: rerank off = unchanged v1/hybrid path (the scorer is never called). Rerank on = 20 candidates (vector top 20, or hybrid top 20), cross-encoder scores them, best k returned.
- The reranker score is stored in the new `SearchResult.rerank_score` (None when rerank is off). `score` keeps its meaning (cosine or RRF). Scores are raw model outputs, not limited to 0..1. The "I don't know" threshold is v2-5, not built.
- `rerank()` and `retrieve()` take a `scorer` function, so tests use a fake and never load the model.
- Eval, 17 questions, top 4:

  | Mode | hit@4 | rank-1 | MRR |
  |---|---|---|---|
  | Vector only (v1 baseline) | 17/17 | 14/17 | 0.887 |
  | `--rerank` | 17/17 | 12/17 | 0.804 |
  | `--hybrid` | 17/17 | 13/17 | 0.833 |
  | `--hybrid --rerank` | 17/17 | 12/17 | 0.804 |

- Result: the reranker did NOT beat the baseline. Vector only to `--rerank`: better on rag008 (4 to 3) and rag009 (2 to 1); worse on rag005 (1 to 4), rag011 (1 to 2) and rag012 (1 to 4). Hybrid + rerank equals vector + rerank in score, because the reranker sees almost the same 20 chunks.
- Likely reason (not tested): the 17 questions are customer-style paraphrases, but the MS MARCO cross-encoder was trained on web-search queries and only sees the chunk text, not its title or heading. Not tuned in this session. Ideas for later: add the title/heading to the text the reranker reads, or compare other rerankers (would need your OK).
- RERANK and HYBRID_SEARCH stay off by default.
- Title experiment (tried, then reverted): the reranker read "title - heading + text" instead of the plain chunk text. Result: hit@4 94%, rank-1 13/17, MRR 0.824, worse than the baseline 0.887. Reverted. On this eval, plain vector search is the best mode.

## Decisions in v2-3

- Real labels in the 48 chunks: `service` = `all` (28 chunks, 8 docs), `food` (6), `instamart` (9). `topic` = refunds 17, account 7, cancellation 7, payments 5, delivery 5, quality 3. The "general" label is `all`. Lists of valid values: `VALID_SERVICES`, `VALID_TOPICS` in constants.py; a test checks them against the help-doc front matter.
- `service="food"` keeps `food` AND `all` chunks (same for instamart), so shared refund / payment / fee docs stay searchable. `service="all"` means only `all`. `topic` is an exact match, no fallback. Both given = AND. Unknown value raises `ValueError`.
- Explicit arguments only (no guessing from keywords). `search(query, k, service, topic)` builds a Chroma `where`; `retrieve(..., service, topic, metadata_filter=None)` reads `METADATA_FILTER`. Switch off: service / topic are ignored (even invalid ones) and the vector function is called exactly as before.
- BM25: chunks are filtered first, so BM25 word weights come from the filtered chunks only. Hybrid and rerank paths both get filtered candidates.
- Eval: new optional `service` per question. Rule fixed before looking at results: a question gets a service only if the sentence itself names it. 9 of 17: rag001, rag008, rag006, rag009, rag012 = food; rag004, rag010, rag011, rag014 = instamart. rag005 skipped ("paneer" could be either). `--filter` forces the switch on and prints `Filtered questions: 9 of 17`; unlabelled questions run unfiltered. Topic is not in the eval (it would be guessing).
- Results (17 questions, top 4):

  | Mode | hit@4 | rank-1 | MRR |
  |---|---|---|---|
  | Vector only (baseline, filter off) | 17/17 | 14/17 | 0.887 |
  | `--filter` | 17/17 | 15/17 | 0.941 |
  | `--hybrid --filter` | 17/17 | 14/17 | 0.892 |
  | `--rerank --filter` | 17/17 | 12/17 | 0.824 |
  | `--hybrid --rerank --filter` | 17/17 | 12/17 | 0.824 |

- What changed with `--filter` (vector only): rag001 3 to 2, rag008 4 to 2, rag009 2 to 1; nothing got worse. Caveat: the filter gives this only because the question text names the service; a wrong service from the receptionist would hide the right doc (except `all` docs). Only 9 questions are filtered, so treat the gain as indicative.
- METADATA_FILTER stays off by default. `answer.py` and `search_cli.py` do not use `retrieve()` yet.

## Decisions in v1-1

- Token size is estimated as words x 1.3 (no tokenizer in chunking). Limit is 230 words, overlap 30 words.
- Chunk text starts with its `##` heading line. The `#` title line is dropped (title is metadata).
- Chroma collection uses cosine distance; vectors are normalized. Re-running ingest deletes and recreates the collection.
- Windows prints a harmless Hugging Face symlink warning on the first model download.

## Decisions in v1-2

- `CHROMA_DIR` and `COLLECTION_NAME` live in `swaad/rag/constants.py`; ingestion and search both import them.
- Query prefix `QUERY_PREFIX` (bge recommendation) is used for questions only, not documents. Set it to "" to switch off. Not yet compared with/without.
- Score = 1 - cosine distance (higher is closer). Late-delivery test only checks refunds-late-delivery.md is in the top 4: for "I got my food 40 minutes late" it was rank 3 and 4, not 1 (a v2 problem).
- `answer_question` takes `llm` and `search_fn` parameters so tests use fakes and make no API calls.
- API-error message shows only the exception class name, never the message, key or headers.
- `google_api_key` and `llm_model` default to "" in Settings; the missing-key check is in `answer.py`.
- Sources come from `used_excerpts` (structured output, `LLMReply`). Out-of-range and non-integer numbers are ignored. A reply equal to the "could not find" text (trimmed, ignoring case) gets no sources. The CLI prints no `Sources:` section when empty.
- The real Gemini call (`ask_cli`) has not been run yet: needs GOOGLE_API_KEY and LLM_MODEL in `.env`.

## Decisions in v1-3

- Questions are stored as JSONL (`evals/rag_questions.jsonl`), not YAML as SPEC section 15 says, because PyYAML is not in SPEC section 3. Each line: `id`, `question`, `expected_sources`, `note`.
- A hit means ANY file in `expected_sources` is found. Rank is counted per chunk: the position of the first chunk whose source is expected.
- The eval is retrieval only (no Gemini calls). MRR counts a MISS as 0. First run: hit rate@4 100%, rank 1 in 3 of 4, MRR 0.833 (late-delivery question is rank 3).
- No negative (no-answer) questions until the v2 reranker threshold exists. SPEC section 9 only defines "nothing relevant" through a reranker score threshold.
- The conversation eval runner (`evals/run.py`, LLM judge, results files) is v5, not built here.

## Open questions for v3

- COD orders: missing/wrong-item refunds go to 'original payment' but COD has none. Decide in v3.