# Build notes

| Session | What was built | Last commit |
|---|---|---|
| v0-1-setup-config-db | tools, skeleton, config.py + test, swaad database and user | 18b854f |
| v0-2-db-models | 7 SQLAlchemy models, session.py, model tests | 32ecd88 |
| v0-3-seed-data | seed script (1,000 orders, planted O100231), seed tests | de4c5c5 |
| v0-4-help-docs | 12 help documents, structure tests, open question for v3 | af3de91  |
| v1-0-project-context | CLAUDE.md updated for v1, flow.md and bugs.md created | |

## Open questions for v3

- COD orders: missing/wrong-item refunds go to 'original payment' but COD has none. Decide in v3.