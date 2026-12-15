# Build notes

| Session | What was built | Last commit |
|---|---|---|
| v0-1-setup-config-db | tools, skeleton, config.py + test, swaad database and user | 18b854f |
| v0-2-db-models | 7 SQLAlchemy models, session.py, model tests | 32ecd88 |
| v0-3-seed-data | seed script (1,000 orders, planted O100231), seed tests | de4c5c5 |
| v0-4-help-docs | 12 help documents, structure tests, open question for v3 | af3de91  |
| v1-0-project-context | CLAUDE.md updated for v1, flow.md and bugs.md created | 9fe7202 |
| v1-1-ingest | chunking.py, ingest_docs.py, embedding_model setting, chunking tests (48 chunks in Chroma) | |

## Decisions in v1-1

- Token size is estimated as words x 1.3 (no tokenizer in chunking). Limit is 230 words, overlap 30 words.
- Chunk text starts with its `##` heading line. The `#` title line is dropped (title is metadata).
- Chroma collection uses cosine distance; vectors are normalized. Re-running ingest deletes and recreates the collection.
- Windows prints a harmless Hugging Face symlink warning on the first model download.

## Open questions for v3

- COD orders: missing/wrong-item refunds go to 'original payment' but COD has none. Decide in v3.