# How the code runs

**Rule:** every session adds or updates the flow it changed.

## 1. Settings (`swaad/config.py`)

1. Python imports `swaad/config.py`. It works out the project root (the folder above `swaad/`) and points `ENV_FILE` at `.env` in that root.
2. Some code calls `get_settings()`.
3. The first call builds a `Settings` object. pydantic-settings reads the environment variables and the `.env` file.
4. `Settings` has one field, `database_url`. If `DATABASE_URL` is missing, building it fails with an error.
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

## 4. Tests

Run with `uv run pytest`.

1. pytest reads `pyproject.toml`. `pythonpath = ["."]` puts the project root on the import path, so `import swaad` and `import scripts` work.
2. `tests/test_config.py` sets `DATABASE_URL` with `monkeypatch` and checks that `Settings` reads it.
3. `tests/test_models.py` looks at the table definitions only (7 tables, check constraints, a foreign key). It does not connect to PostgreSQL.
4. `tests/test_seed.py` calls `generate_seed_data` once (a module-scoped fixture) and checks the data in memory: counts, statuses, money, heavy customers, the planted order and the big orders. It does not write to the database.
5. `tests/test_help_docs.py` reads the markdown files in `data/help_docs/` and checks the file list, front matter, length and headings.
