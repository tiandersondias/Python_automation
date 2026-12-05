# Warehouse inventory utilities

This project contains PostgreSQL schema and reporting utilities for inventory
replenishment, ABC slotting, batch picking, and inventory accuracy.

## Setup

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install -r requirements-dev.txt
```

The project uses PostgreSQL. Set a connection URL before running the Python
utilities:

```bash
export DATABASE_URL="postgresql://user:password@localhost/warehouse"
```

Initialize a new database with the migration runner:

```bash
.venv/bin/python migrate.py
```

See [MIGRATIONS.md](MIGRATIONS.md) for migration and rollback procedures.
See [DEPLOYMENT.md](DEPLOYMENT.md) for production TLS, roles, network,
backup, and recovery guidance.

## Frontend

The Reflex frontend provides the initial warehouse operations dashboard:

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/reflex run
```

The app is organized under `warehouse_dashboard/`. The dashboard loads live
PostgreSQL data for the overview, inventory, orders, picking, and reports views.
Use the Refresh control to reload operational data and the report Download CSV
control to export the selected report.

To populate a local database with repeatable demonstration data:

```bash
DATABASE_URL="postgresql://postgres:postgres@localhost:5432/warehouse" \
  .venv/bin/python seed_mock_data.py
```

The seed replaces only its own `DEMO-*` SKUs, `DEMO-*` locations, and `9000001`
through `9000004` orders, so it can be rerun without duplicating demo records.

## Docker

For a local containerized app and PostgreSQL database, create a `.env` file
from `.env.example` and set `POSTGRES_PASSWORD`, `WAREHOUSE_USERNAME`, and
`WAREHOUSE_PASSWORD`. Then run:

```bash
docker compose up --build
```

The app is available at `http://localhost:3000`, and Compose includes Redis so
the app runs with the shared state manager used for multi-replica deployments.
The Compose app container applies pending migrations before starting Reflex.
Load demonstration records after the containers are running with:

```bash
docker compose exec app python seed_mock_data.py
```

The Dockerfile builds the frontend in a separate stage so the runtime image
does not download Bun or frontend packages at startup. The container health
check uses Reflex's `/_health` endpoint.

Tune `DASHBOARD_ROW_LIMIT`, `DB_POOL_MIN_SIZE`, `DB_POOL_MAX_SIZE`, and the
`DB_*_TIMEOUT*` variables from `.env.example` for the expected data volume and
database connection budget. Login and data-load failures are written to the
application log.

For production, use managed PostgreSQL and Redis services, provide
`DATABASE_URL`, `REDIS_URL` (when running more than one replica), and the login
credentials from the deployment secret manager, and run migrations as a
separate controlled job instead of automatically from the application
container.

Migration safety tests cover rollback of failed migrations and rejection of
out-of-order files; run the PostgreSQL integration suite to exercise them.
For a disposable database or a direct `psql` workflow, the compatibility
entry point `sql/schema.sql` includes the same versioned migrations in order.

## Utilities

```bash
.venv/bin/python reorder_point.py
.venv/bin/python batch_picking.py
```

The utilities exit with status 1 and print an actionable message if
PostgreSQL is unavailable or the required tables have not been migrated.
Connection URLs and credentials are not included in error messages.

`reorder_point.py` reads `daily_demand` and each SKU's `lead_time_days`.
`batch_picking.py` produces an executable walking-order plan for open pick lines
using warehouse location and `pick_sequence`. Each output row includes the
`batch_id`, `order_id`, `pick_line_id`, SKU, location, quantity, route fields,
and total units assigned to that batch, so CSV/JSON output can be handed to a
picker or downstream execution process without reconstructing order membership.

Both utilities support `--output-format table|csv|json`. Reorder points also
support `--service-level-z`, which must be greater than zero:

```bash
.venv/bin/python reorder_point.py --service-level-z 1.96 --output-format csv
.venv/bin/python batch_picking.py --output-format json
```

Batch picking uses a default capacity of 100 units, assigns complete orders
greedily without splitting them, and accepts a custom capacity. The planner
rejects any order larger than the configured capacity:

```bash
.venv/bin/python batch_picking.py --max-units 250
```

The ABC report currently uses completed picks from the last 90 days and an
80% cumulative threshold. Change those report parameters through a reviewed
SQL migration or a future parameterized report wrapper rather than embedding
credentials or ad-hoc SQL in shell history.

The SQL reports can be run directly with `psql`:

```bash
psql "$DATABASE_URL" -f sql/abc_slotting.sql
psql "$DATABASE_URL" -f sql/batch_picking_by_zone.sql
psql "$DATABASE_URL" -f sql/inventory_accuracy_checks.sql
```

ABC slotting uses completed (`PICKED`) lines from the last 90 days. Inventory
accuracy uses the latest cycle count for each SKU/location pair.
`SHORT` pick lines require a reason and a positive short quantity not exceeding
the requested quantity. New writes reject future demand dates, blank location
zones, nonpositive pick sequences, and invalid transitions away from completed
pick-line states. Run `sql/data_quality_checks.sql` to review legacy records
that need cleanup before validating the `NOT VALID` constraints.

The CLI utilities log report parameters, UTC generation timestamps, and
failure categories to stderr without logging database URLs or credentials.
Migration `003_audit_history.sql` adds history tables and triggers for pick
status transitions and stock quantity changes. Migration
`005_audit_security.sql` records the authenticated PostgreSQL session user
alongside the application actor and restricts public execution of the trigger
functions. Applications can identify the acting operator for these triggers with:

```sql
SELECT set_config('app.user', 'operator-id', true);
```

For production deployments, use separate PostgreSQL roles for runtime access
and migrations. Review and adapt `sql/security_roles.sql` as an administrator;
it intentionally contains no passwords. Store credentials in the deployment
secret manager, grant only the required schema/table privileges, and never use
the migration role as the application `DATABASE_URL`.

Audit history is retained by default. Review eligible rows with
`sql/audit_retention.sql`, then call `operations.purge_audit_history()` from a
controlled maintenance job with an explicit cutoff date. Use `dry_run=True`
first and take a verified backup before deletion. Report failures emit
`alert=report_failure` markers for log-based monitoring.

## Tests

```bash
.venv/bin/python -m pytest
.venv/bin/ruff format --check .
.venv/bin/ruff check .
```

PostgreSQL query results are converted through the project’s psycopg cursor
adapter in `database.py`, avoiding unsupported raw-connection warnings from
`pandas.read_sql_query`.

The PostgreSQL integration test is skipped unless `TEST_DATABASE_URL` is set.
Use a disposable test database rather than the production database:

```bash
export TEST_DATABASE_URL="postgresql://user:password@localhost/warehouse_test"
.venv/bin/python -m pytest tests/test_postgres_integration.py -q
```

The integration fixture creates and removes an isolated PostgreSQL schema,
applies `migrations/001_initial.sql`, and validates the SQL reports and Python query
functions against PostgreSQL.
