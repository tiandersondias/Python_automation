# Production deployment checklist

## Secrets and connection security

- Store `DATABASE_URL` in the deployment platform's secret manager.
- Store `WAREHOUSE_USERNAME` and `WAREHOUSE_PASSWORD` in the deployment
  platform's secret manager. Do not commit or log either value.
- Configure a long, randomly generated password and rotate it through the
  secret manager. The current frontend authentication is session-scoped and
  users must sign in again after a browser refresh or server restart.
- Use the `warehouse_app` role for runtime reports and updates.
- Use `warehouse_migrator` only from a controlled migration job.
- Require TLS with `sslmode=verify-full` and a managed CA bundle in production.
- Never put passwords in committed files, logs, command history, or CI output.
- Keep production and test databases on separate hosts or databases.

Example shape only:

```text
postgresql://warehouse_app:<secret>@db.example.com:5432/warehouse?sslmode=verify-full
```

## Network and database access

- Restrict PostgreSQL ingress to application and migration networks.
- Do not expose PostgreSQL directly to the public internet.
- Use firewall/security-group rules and rotate credentials regularly.
- Confirm the runtime role cannot create schemas, alter tables, or run migrations.
- Apply the audit-owner section of `sql/security_roles.sql` so audit trigger
  functions are owned by the non-login `warehouse_audit_owner` role.
- Ensure the runtime role cannot insert, update, delete, or truncate audit
  history, and treat `database_user` as the authoritative database identity;
  `app.user` is supplemental application attribution.
- Review `sql/security_roles.sql` before applying it to a shared database.

## Backups and recovery

- Take a backup before every migration or audit-retention deletion.
- Test restoring a backup into an isolated PostgreSQL instance.
- Record backup age, restore result, and migration version.
- Keep enough audit-history retention to meet operational and compliance needs.

## Deployment order

1. Provision or rotate secrets in the secret manager.
2. Verify network access using the runtime role.
3. Back up the database.
4. Run `.venv/bin/python migrate.py` with the migration role.
5. Run smoke tests using the runtime role.
6. Monitor `alert=report_failure` logs and database health metrics.

## Frontend startup

Run the Reflex application in production mode behind the deployment platform's
TLS termination or reverse proxy:

```bash
.venv/bin/reflex run --env prod --single-port
```

Set `DATABASE_URL`, `WAREHOUSE_USERNAME`, and `WAREHOUSE_PASSWORD` before
starting the process. The application calls `set_config('app.user', ...)` for
database report connections so audit triggers can attribute operations to the
signed-in operator.

Set `REDIS_URL` when running more than one application replica. Without Redis,
Reflex uses its single-process disk state manager, so sessions are tied to one
instance and are lost when it restarts. Point all replicas at the same managed
Redis instance and keep the application code and lockfiles identical across
replicas.

The application exposes Reflex's health endpoint at `/_health`. Route platform
health checks and load balancers to it; it returns a non-200 status when a
configured Redis dependency is unavailable. The database pool connects lazily,
so `/_health` does not prove PostgreSQL is reachable; alert on `*_load_failed`
logs and database metrics as well. Terminate TLS and enforce rate limits at the
reverse proxy; the built-in login throttle is per session and is not a
substitute for network-level rate limiting.

Reflex telemetry is disabled in `rxconfig.py`.

## Database pool and query limits

The application uses a psycopg connection pool and runs database work in worker
threads so slow queries do not block the Reflex event loop. Tune these
variables for the database and replica count:

- `DB_POOL_MIN_SIZE` and `DB_POOL_MAX_SIZE` set the pool size. Size the
  per-replica maximum so replicas together stay below the database connection
  limit.
- `DB_POOL_TIMEOUT` bounds how long a request waits for a pooled connection.
- `DB_CONNECT_TIMEOUT` bounds each new database connection attempt.
- `DB_STATEMENT_TIMEOUT_MS` and `DB_LOCK_TIMEOUT_MS` cancel runaway statements
  and lock waits.
- `DASHBOARD_ROW_LIMIT` caps inventory rows, open orders, report rows, and
  open pick lines returned to the browser. Picking fails closed with an
  actionable error when open pick lines exceed the limit, rather than silently
  showing an incomplete picking plan.

Set these values in `.env` when using `docker-compose.yml`; Compose forwards
them to the application. For `docker run`, pass any override with `-e`.

## Observability

Login successes, failures, lockouts, logouts, and data-load failures are written
to standard error through Python logging. Collect container or platform logs and
alert on repeated `login_failed`/`login_locked` events and `*_load_failed`
events. Credentials are never logged. Pair application logs with PostgreSQL
connection, timeout, and error metrics from the managed database service.

## Docker image

The image is built in two stages. The builder installs the pinned frontend
dependencies and builds the production frontend, so container startup does not
need to download Bun, Node packages, or rebuild assets from the network. The
runtime image contains the prebuilt frontend, runs as the unprivileged
`appuser`, and declares a health check against `/_health`.

Build and run the application image with:

```bash
docker build -t warehouse-dashboard .
docker run --rm -p 3000:3000 \
 -e DATABASE_URL="$DATABASE_URL" \
 -e WAREHOUSE_USERNAME="$WAREHOUSE_USERNAME" \
 -e WAREHOUSE_PASSWORD="$WAREHOUSE_PASSWORD" \
 warehouse-dashboard
```

Add `-e REDIS_URL="$REDIS_URL"` when running more than one replica. Use a
managed PostgreSQL service and managed Redis for production. Do not run the
Compose PostgreSQL or Redis containers as production services without a
separate backup, restore, upgrade, and secret-management plan. Do not let the
application image run migrations automatically in production; execute
`migrate.py` as a controlled deployment step with the migration role.
