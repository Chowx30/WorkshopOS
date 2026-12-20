# WorkshopOS production deployment

WorkshopOS targets a BDT 0 university demonstration using one Render Free web service in Singapore, the existing Supabase Free database, and optional Gemini Free API usage for named fictional workshops. The initial service configuration closes all application routes with HTTP 503. Its health endpoint stays available. Keep public access and automatic deployment off until Ibrahim authorizes the release.

## Render setup and initial deployment

1. Get approval for the GitHub release ref, the exact Supabase project and database, and the change window. In GitHub, review and merge or push the approved revision through the usual release process. Keep the previous compatible revision available for rollback.
2. In Render, connect the repository. Apply `render.yaml` as a Blueprint after approval, or use **New → Web Service** with Python, Free, Singapore, `./scripts/build.sh`, `./scripts/start.sh`, `/healthz/`, and automatic deployments disabled. Confirm the Blueprint creates only the web service. Use the assigned `.onrender.com` hostname and Render TLS. Gunicorn uses Render's `PORT` and binds to all interfaces behind Render's edge. [Render Blueprint specification](https://render.com/docs/blueprint-spec), [Render web services](https://render.com/docs/web-services), [Render regions](https://render.com/docs/regions).
3. Add `SECRET_KEY` and `DATABASE_URL` through the Render Environment page. Add the downloaded Supabase CA as a Render secret file named `supabase-ca.pem`. Review environment settings below. Keep `WORKSHOPOS_SITE_OPEN=false`, registration closed, and Gemini and the scheduler route disabled for the first deployment.
4. Confirm the closed service built and `GET /healthz/` returns 200 over HTTPS. The health route is a process liveness check and sends no queries to PostgreSQL. A redirect response alone does not confirm the HTTPS deployment is working. [Render health checks](https://render.com/docs/health-checks).
5. Use the explicit migration procedure below from an authorized operator machine against the exact project. Take a backup and verify restoration first. If the dataset is authorized, run the separate dry run and seed steps in the [faculty demonstration guide](faculty-demonstration.md).
6. Run the [release checklist](final-release-checklist.md). Choose a window for opening the application and confirm that its URL may be accessed publicly. Set `WORKSHOPOS_SITE_OPEN=true` and redeploy at that time. Keep registration closed except for supervised registration checks. Verify headers, login, database access and the closed-registration behavior before sharing the demo URL.

Free Render services cannot use the Blueprint pre-deploy command, SSH, or one-off jobs. Apply database migrations from the operator machine before opening the site or deploying an update that needs the new schema. Builds collect assets offline and startup runs Gunicorn. Neither script applies migrations. [Render Free restrictions](https://render.com/docs/free), [Render pre-deploy configuration](https://render.com/docs/blueprint-spec).

## Environment settings

Use a secret manager or owner-only environment file outside the repository for operator credentials. Inject credentials into the process without shell tracing, command-line passwords, logs, or screenshots. The production and static-build settings ignore the local `.env`.

| Variable | Release setting |
| --- | --- |
| `SECRET_KEY` | Required. Generate a unique random key with at least 50 characters and store it as a secret. |
| `DATABASE_URL` | Required. PostgreSQL URL for the intended project and role. URL-encode credentials. Use the dashboard's session pooler details for IPv4. |
| `WORKSHOPOS_DB_CA_FILE` | Defaults to `/etc/secrets/supabase-ca.pem`. Use the project CA obtained from Supabase. A local authorized operator can supply an absolute path. |
| `WORKSHOPOS_DB_CONN_MAX_AGE` | Defaults to 0 seconds, closing Django connections after each request. Can be set to at most 60 seconds after measuring latency and connection use. |
| `PYTHON_VERSION` | Render Blueprint pins `3.13.18`. Confirm it in the build log. Render reads this key when selecting Python. [Render Python versions](https://render.com/docs/python-version). |
| `PORT` | Render injects it. Gunicorn defaults to 10000 for local production smoke testing. |
| `WORKSHOPOS_BIND_HOST` | Defaults to `0.0.0.0`. Use `127.0.0.1` for a local production smoke test behind a local TLS proxy. |
| `ALLOWED_HOSTS` | Exact comma-separated hosts. Render's assigned hostname is added from `RENDER_EXTERNAL_HOSTNAME`. Supply any approved custom hostname explicitly. |
| `CSRF_TRUSTED_ORIGINS` | Comma-separated exact HTTPS origins. The assigned Render HTTPS origin is added automatically. |
| `DEBUG`, `WORKSHOPOS_REQUIRE_HTTPS` | Development settings. Production sets debug off and redirects HTTP to HTTPS. |
| `WORKSHOPOS_TRUST_HTTPS_PROXY` | Set to true behind the Render edge as in the Blueprint. Verify HTTPS cookies and the forwarded scheme in the closed deployment. |
| `WORKSHOPOS_TRUST_CLIENT_IP` | Defaults to false. Enable only after verifying that the final forwarded IP value is set by a trusted proxy and cannot be supplied by a client. Until then, login requests can share the proxy's IP bucket. |
| `WORKSHOPOS_HSTS_SECONDS` | Defaults to 300. Increase after testing HTTPS on the exact hostname. |
| `WORKSHOPOS_HSTS_INCLUDE_SUBDOMAINS`, `WORKSHOPOS_HSTS_PRELOAD` | Default to false. Review ownership and full HTTPS coverage before enabling either, especially on a custom domain. |
| `WORKSHOPOS_SITE_OPEN` | Default false. Open only for the approved demonstration. |
| `WORKSHOPOS_REGISTRATION` | `closed` (default), `customers` (Car Owner accounts only), or `open` (both account types). |
| `WORKSHOPOS_ALERT_TOKEN` | Blank disables the machine endpoint. To enable it, inject a unique random secret of at least 32 characters. |
| `WORKSHOPOS_STATIC_ROOT` | Optional absolute override for static collection and serving. Keep the build and runtime value the same. Defaults to the project's collected static directory. |
| `GEMINI_API_KEY` | Optional server-side secret. Keep it empty for the initial deployment and when testing without a provider. |
| `GEMINI_MODEL` | Defaults to `gemini-3.1-flash-lite`. Verify that the active project offers it on the free tier. |
| `GEMINI_ALLOWED_WORKSHOP_IDS` | Comma-separated IDs of explicitly approved fictional workshops. Blank denies access to all. Registering a new workshop does not enable it. |
| `GEMINI_MAX_API_REQUESTS`, `GEMINI_MAX_TOOL_CALLS` | Existing turn limits, defaulting to 4 API requests and 6 tool calls. |
| `GEMINI_WEB_REQUESTS_PER_MINUTE` | Defaults to 8 shared web requests per minute. |
| `GEMINI_WEB_REQUESTS_PER_DAY` | Defaults to 60 shared provider requests per day for this database, resetting at midnight Pacific time. Set it at or under the active project's quota and retain headroom for a second client or CLI usage. |
| `WORKSHOP_MAP_TILE_URL`, `WORKSHOP_MAP_ATTRIBUTION`, `WORKSHOP_MAP_ATTRIBUTION_URL` | Browser tile URL and matching public attribution. Default uses HTTPS OpenStreetMap tiles, browser caching and visible attribution. [OSMF tile policy](https://operations.osmfoundation.org/policies/tiles/). |

The deployment uses one Gunicorn worker with two threads and a 120-second worker timeout. WhiteNoise serves compressed, content-hashed files with immutable caching. Django verifies the PostgreSQL certificate and hostname, with a five-second connection timeout. The production log format keeps request status and error type while omitting raw request data, SQL and tracebacks. [WhiteNoise Django configuration](https://whitenoise.readthedocs.io/en/stable/django.html), [Django deployment checklist](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/).

## Supabase connectivity and Data API review

Use the Supabase **Connect** dialog's Session pooler host and port 5432 on an IPv4-only network. Use the pooler-formatted username from the dashboard. The direct endpoint also works where the operator or host has supported IPv6 connectivity. Keep session mode for Django's PostgreSQL driver's prepared statements, session behavior and explicit transactions. Download the CA certificate from Supabase and require `verify-full` in Django and PostgreSQL tools. Check the server/version and available connections with the approved role during the change window. [Supabase PostgreSQL connection options](https://supabase.com/docs/guides/database/connecting-to-postgres), [Supabase SSL enforcement](https://supabase.com/docs/guides/platform/ssl-enforcement).

The Django authentication boundary does not govern requests made to Supabase's Data API. Before opening Render, review the target project's API settings and the effective privileges, RLS policies, exposed schemas, views, and RPC functions. An authorized operator can start with this read-only catalog inspection in the intended project.

```sql
select n.nspname as schema_name, c.relname, c.relrowsecurity, c.relforcerowsecurity,
       has_table_privilege('anon', c.oid, 'SELECT, INSERT, UPDATE, DELETE') as anon_access,
       has_table_privilege('authenticated', c.oid, 'SELECT, INSERT, UPDATE, DELETE') as authenticated_access
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
where c.relkind in ('r', 'p', 'v', 'm')
  and n.nspname = 'public'
  and c.relname ~ '^(accounts|assistant|auth|billing|bookings|customers|django|inventory|job_cards|notifications|operations|quotations|vehicles|workshops|workspace)_'
order by 1, 2;

select schemaname, tablename, policyname, roles, cmd, qual, with_check
from pg_policies where schemaname = 'public'
order by tablename, policyname;
```

If the project has no authorized consumers of the Data API, disable it in the Supabase project settings after approval. If it has consumers, preserve their API surface and review effective grants on each application table, column, view, sequence and function. Remove grants to API roles and `PUBLIC` only on reviewed WorkshopOS objects, review default grants for the migration owner so new tables start private, and verify which objects and functions remain exposed. Where an authorized API integration uses RLS, check its policies with isolated accounts. Verify the application still works using its direct SQL role. Prefer a dedicated runtime role with only the required schema/table/sequence access, a separate schema-owning migration role, and no Supabase service key in Django or browser code. The live privilege review and any settings changes require the database owner's approval. [Supabase Data API security](https://supabase.com/docs/guides/api/securing-your-api).

## Backup, migration, and rollback

Use a private workstation with a PostgreSQL client major version compatible with the server. Have an owner approve a backup scope based on the project. For a database shared with unrelated applications, use Supabase's supported backup tooling or a reviewed archive list covering the required Django tables, sequences, constraints and extensions. Keep a free-tier manual backup on storage available for restore. Use environment values for host, port, user, and database and an owner-only `PGPASSFILE` for each target. Keep archives private and encrypted at rest. [Supabase database backups](https://supabase.com/docs/guides/platform/backups), [PostgreSQL pg_dump](https://www.postgresql.org/docs/17/app-pgdump.html).

```sh
umask 077
export PGSSLMODE=verify-full
export PGSSLROOTCERT=/secure/path/supabase-ca.pem
export PGPASSFILE=/secure/path/source.pgpass
# Set PGHOST, PGPORT, PGDATABASE, and PGUSER to the reviewed source details.
pg_dump --no-password --format=custom --file=/secure/path/workshopos-before-release.dump
pg_restore --list /secure/path/workshopos-before-release.dump > /secure/path/backup-contents.txt

# In a new shell use the disposable restoration target, its CA, and its own PGPASSFILE.
# Set PGHOST, PGPORT, PGDATABASE, and PGUSER to the verified scratch destination.
pg_restore --no-password --exit-on-error --single-transaction --no-owner --no-privileges \
  --dbname="$PGDATABASE" /secure/path/workshopos-before-release.dump
```

Inspect the archive list, review the restore diagnostics, and compare application rows and migrations in the restored database. Test login, isolation, and a rollbackable write in the scratch copy. Managed provider schemas and role grants need a separate recovery procedure beyond this application rehearsal. [PostgreSQL pg_restore](https://www.postgresql.org/docs/17/app-pgrestore.html).

Before migration, close the app and stop the alert scheduler. On the authorized machine, load the production settings and the migration role's `DATABASE_URL`, certificate path, `SECRET_KEY`, and exact `ALLOWED_HOSTS`. Check the database identity against the dashboard independently before starting. Supply `TARGET_ROLE` as the login string in the URL, including any Supabase pooler suffix.

```sh
export DJANGO_SETTINGS_MODULE=config.production
python manage.py check --deploy
python manage.py verify_migrate --engine postgresql --host "$TARGET_HOST" \
  --port "$TARGET_PORT" --name "$TARGET_DB" --role "$TARGET_ROLE" --allow-remote
# After backup, restore rehearsal, and review of the exact plan:
python manage.py verify_migrate --engine postgresql --host "$TARGET_HOST" \
  --port "$TARGET_PORT" --name "$TARGET_DB" --role "$TARGET_ROLE" --allow-remote --apply
# Run the plan again and confirm that no operations remain.
```

This release adds `operations.0001_initial` for rate buckets and the demo manifest. It has no data backfill. For an application rollback, close the site, disable scheduled checks and Gemini, and redeploy the previous verified compatible revision. Keep the additive tables in place. If data recovery is needed, restore to a separate verified target, compare records and constraints, then arrange a controlled switch to the recovered database. A direct restore over the running database can destroy changes made since the backup.

## Notification scheduler

Render's managed cron has a minimum charge. Supabase Cron can run SQL or HTTP, but five-minute HTTP calls to the Render free service would keep it active. The default is an authenticated operator check at natural demo milestones. A no-cost five-minute cadence is available during a supervised session through an awake operator machine that runs the management command directly against the approved database. That does not make background scheduling available when the machine sleeps, disconnects, or shuts down. [Render Cron pricing](https://render.com/docs/cronjobs), [Supabase Cron](https://supabase.com/docs/guides/cron).

```sh
python manage.py check_operational_alerts --engine postgresql --host "$TARGET_HOST" \
  --port "$TARGET_PORT" --name "$TARGET_DB" --role "$TARGET_ROLE" --allow-remote
```

For the supervised cadence, put the command in an owner-only shell wrapper outside the repository with absolute checkout and virtualenv paths. Load its runtime configuration from an owner-only credential file or the operator's secret manager. Use ordinary application permissions. Run the wrapper manually against the approved target and verify that eligible expired quotations and overdue repairs appear once. If the approved machine runs cron, add a temporary entry using absolute paths, capture only the count output in a private log, and verify two successive runs and the expected notifications.

```cron
*/5 * * * * /absolute/private/workshopos-alert-check >> /absolute/private/workshopos-alert-check.log 2>&1
```

Remove the entry when the session ends and remove its wrapper and credentials. If using a trusted HTTPS scheduler for explicitly approved runs, enable the optional `POST /operations/alerts/` route and use an `Authorization: Bearer …` header with an empty body. Keep the token in protected client configuration, such as an owner-only curl config file. Wrong or absent credentials are rejected, and valid responses contain only a success flag. Disable the endpoint when there is no scheduler and revoke a token that may have leaked. Both entry points use the same database deduplication and shared notification logic.

## Cost and troubleshooting

- Render Free services spin down after 15 minutes of inactivity. Allow about a minute for the first request after sleep and open the demo once at the beginning of the session. Free instance hours are shared across the workspace, and bandwidth, build usage and outbound traffic rules can affect availability. Avoid paid plans, disks, background workers and artificial keep-alive traffic. [Render Free](https://render.com/docs/free).
- The existing Supabase Free database includes 500 MB of database capacity and a project may pause after inactivity. Check storage, connection and egress budgets and project status before the session. Resume it through the dashboard if necessary. A paid shared pooler alternative or IPv4 add-on is unnecessary for this setup when the free Session pooler is available. [Supabase Free database guidance](https://supabase.com/kb/faqs/platform/database-only-cost), [Supabase pricing](https://supabase.com/pricing).
- Gemini quotas vary by model and project. Verify availability and usage in AI Studio before class. Free-tier request data may be used to improve Google products. Use synthetic business data and sample speech. Keep billing disabled. If quota is exhausted, pause Ask AI and demonstrate the Django workflows until provider quota resets. [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing), [Gemini rate limits](https://ai.google.dev/gemini-api/docs/rate-limits).
- A 503 on application routes while health returns 200 is expected when the site is closed. For an unexpected 503 or database error, check the Render deploy status, the Supabase project's status, the session-pooler host and role, the mounted CA and the migration plan. For map trouble, check the tile provider and use the discovery list during an outage. Reported browser and TLS tests used disposable local services.

## Credential rotation

1. Schedule a closed window and disable the scheduler. Rotate the Django key in the approved secret stores and replace the Render secret. Plan for users to sign in again and retry pending approvals or signed links.
2. Rotate the PostgreSQL login in Supabase and update approved runtime and migration references. Confirm the exact database, certificate verification, roles and migrations before opening the site again. Revoke superseded login credentials through the database owner's change process.
3. Replace the Gemini key on the same approved free project or leave it blank. Revoke the old key and review usage and the fictional workshop allowlist.
4. Change previously shared demonstration passwords through Django or an authorized secure admin workflow, verify sessions and distribute replacements through a password manager. Rerunning the demo seed intentionally preserves existing passwords.
5. If used, rotate the scheduler token in the caller's protected store and in Render together. Recheck that authenticated calls work and old tokens fail.
