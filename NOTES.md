# Build notes

| Session | What was built | Last commit |
|---|---|---|
| v0-1-setup-config-db | tools, skeleton, config.py + test, swaad database and user | 18b854f |
| v0-2-db-models | 7 SQLAlchemy models, session.py, model tests | 32ecd88 |
| v0-3-seed-data | seed script (1,000 orders, planted O100231), seed tests | <your v0-3 hash> |

## Open questions for v3

- COD orders: missing/wrong-item refunds go to 'original payment' but COD has none. Decide in v3.