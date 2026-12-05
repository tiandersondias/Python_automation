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
configured Redis dependency is unavailable. Terminate TLS and enforce rate
limits at the reverse proxy; the built-in login throttle is per session and is
not a substitute for network-level rate limiting.

Reflex telemetry is disabled in `rxconfig.py`.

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
