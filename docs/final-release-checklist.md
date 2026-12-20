# WorkshopOS final release checklist

**Verdict: ready for the closed Render rehearsal.** Local verification is complete, and the release migration has been applied to the verified Supabase database. Credential rotation, hosted security acceptance and physical-device rehearsal remain before opening the demo.

## Supabase release verification

- Verified the existing Session pooler with the published Supabase CA and hostname verification. The project also enforces SSL.
- Verified that the unused Data API exposes no application schemas and that the GraphQL extension is absent. Existing SQL grants and default privileges were preserved. Review grants and RLS before enabling the Data API in the future.
- Rehearsed a restore of the protected pre-release archive in disposable PostgreSQL. All 37 source table counts matched.
- Applied only `operations.0001_initial`. All 43 migrations are current. The two new tables are empty, and the existing business table counts and grants matched their pre-migration values. Changes to Django's migration, content-type and permission metadata matched the migration.

## Release files

| Area | New files | Modified files |
| --- | --- | --- |
| Deployment | `render.yaml`, `scripts/build.sh`, `scripts/start.sh`, `config/build.py`, `config/deploy_static.py`, `config/gunicorn.py`, `config/production.py` | `requirements.txt`, `.env.example`, `.gitignore`, `config/settings.py`, `config/urls.py` |
| Release operations | `operations/` models, middleware, views, logging, migration, database verification, demo dataset commands and tests, `templates/errors/release.html` | `accounts/test_runner.py`, `templates/accounts/login.html`, `templates/accounts/register.html` |
| Alerts | `notifications/alerts.py` | `notifications/management/commands/check_operational_alerts.py` |
| Ask AI | — | `assistant/views.py`, `assistant/web_state.py`, `static/js/assistant-voice.mjs` |
| Discovery and static assets | — | `static/js/workshop-discovery.mjs`, `static/js/workshop-map.mjs`, `templates/workshops/map_scripts.html`, `workshops/test_discovery.mjs`, `static/vendor/bootstrap/bootstrap.min.css`, `static/vendor/bootstrap/bootstrap.bundle.min.js` |
| Documentation | `docs/production-deployment.md`, `docs/final-release-checklist.md`, `docs/faculty-demonstration.md` | `README.md` |

## Verified locally

| Check | Result |
| --- | --- |
| Complete isolated Django suite | 739 passed, 0 failed, 12 PostgreSQL-only skips, 751 discovered. The Module 11 SQLite baseline was 727 passes. |
| Disposable PostgreSQL 17.12 concurrency suite | 12 passed, 0 failed, 0 skipped using Django DiscoverRunner. Includes the 10 Module 11 cases plus shared login-rate counters and overlapping alert checks. |
| JavaScript tests and syntax checks | 21 passed, 0 failed, 0 skipped. Syntax checks passed. |
| Django system and migration consistency checks | No system issues. No ungenerated migrations. |
| Django production check | 0 errors and 2 warnings. `security.W005` and `security.W021` flag optional HSTS subdomain and preload settings, which default to off pending hostname review. |
| Fresh migrations | All 43 migrations applied on disposable SQLite and PostgreSQL. |
| Populated database upgrade | A SQLite database created by the archived Module 11 baseline upgraded successfully. All preexisting rows across 37 tables were preserved, accounting for the new migration and generated Django metadata. |
| PostgreSQL safety barriers | Loopback, unique temporary instance, SCRAM, certificate and hostname verification with TLS 1.3, explicit database identity and verified role. |
| Backup and restore | A custom-format dump of disposable seeded PostgreSQL restored into a separate database. The row comparison matched across all 39 application tables, including Django's internal tables. |
| Demo dataset | Dry run, seed and no-op replay passed on disposable PostgreSQL. SQLite tests verified scoped relationships, financial records, idempotence, transaction rollback, and preservation of Northstar. |
| Dependency installation and static build | Gunicorn 27.0.1 and WhiteNoise 6.12.0 installed. `pip check` passed. All 164 assets collected with compressed manifest files. |
| Gunicorn and HTTPS | The production startup script served HTTPS through a loopback TLS proxy. Verified health, HSTS, frame and content-type headers, secure cookies, and compressed immutable Bootstrap CSS. |
| Chromium responsive sweep | 651 page checks passed across 63 owner routes, 27 customer routes and three guest routes at 1440, 1024, 768, 430, 390, 375 and 320 px. Zero page failures, application JavaScript errors or failed local static assets. |
| Authentication and alerts | Tests covered public and admin login sharing rate limits, reset after expiry, restricted registration, CSRF, proxy settings, scheduler bearer authentication, and duplicate prevention under concurrent execution. |
| Git and credentials | Whitespace check passed. The pattern scan reviewed tracked and non-ignored text and found only documented example and test-credential matches. Local credential files remain ignored. |

The end-to-end Chromium run against Gunicorn and PostgreSQL completed customer registration, garage, workshop discovery, booking, acceptance, Job Card conversion, technician assignment, quotation rejection and revision, customer approval, parts issuance, repair completion, invoicing and two payments. Inventory moved from 10 to 9. A BDT 550 approved estimate reconciled to a BDT 450 invoice and payments of BDT 150 and BDT 300. Customer history, notification links, revenue reporting, CSV and three print documents were checked. The directory displayed the hashed Leaflet pin. Tile responses were simulated locally. Ask AI used deterministic workshop-scoped text responses, synthetic Web Audio, and mocked transcription and speech callbacks. It submitted one utterance, played the expected reply, listened again, resumed after a mocked network error, handled microphone denial and released its tracks on stop. The isolated suites preserve the 79-tool registry, scoped selectors, conversation references, confirmation expiry and replay protection. See the existing [Module 11 tool and query audit](final-system-audit.md).

The HTTPS production fixture used 93.0 MiB combined RSS for the Gunicorn master and worker after representative requests. Nine warmed local HTTPS requests per route had median response times of 45.53 ms for the owner dashboard, 25.81 ms for inventory and 41.61 ms for the finance report. These measurements include the local TLS proxy and local PostgreSQL and are specific to this Mac and fixture. The production Python pin is 3.13.18. Local tests ran on 3.13.5. Monitor memory, response times, database connection use and free-tier usage during an approved Render rehearsal. The Module 11 tenant-size audit identified discovery-wide marker filtering and materialized finance exports as capacity checks for larger datasets.

## Required before opening the demo

- [ ] Ibrahim approves the release revision, public URL, target database and deployment window.
- [ ] Confirm the GitHub revision and diff, runs, and rollback revision. Merge, push and tag only if approved.
- [x] Verified the current Supabase Session pooler and role, SSL enforcement, Data API exposure, table and sequence grants, RLS, functions and default privileges. Recheck provider limits during hosted acceptance.
- [ ] Rotate previously shared secrets and demo passwords if required. Confirm the OpenStreetMap attribution and provider settings. Keep Gemini billing and paid hosting settings off.
- [x] Created a private backup, rehearsed the restore, applied the verified migration and confirmed an empty migration plan on the approved database. Use the [deployment procedure](production-deployment.md) for later releases.
- [ ] Set up the Free Singapore Render service and secret file, with the application closed. Verify the build and process health. Check the real edge's HTTP-to-HTTPS redirect, trusted scheme headers, cookies, origins, and actual forwarded client IP behavior before opting into the forwarded-IP setting.
- [ ] Seed the fictional dataset only with approval. Verify that Workshop Owners and Car Owners see their data boundaries, sign-in and logout work, and registration is set to the agreed mode.
- [ ] Run the [faculty rehearsal](faculty-demonstration.md) on a physical phone and laptop. Exercise permission allow and deny, intelligibility, speech playback, follow-up listening, pause and stop on a real microphone. Verify hosted map tiles, navigation, documents and print.
- [ ] If live AI is approved, verify the project's model and free quota from the dashboard, allow only fictional workshop IDs, and use one synthetic text and voice smoke check. Confirm the provider can stay disabled and the app workflow still works.
- [ ] Choose manual alert checks or the temporary operator-owned scheduler. Verify it created one notification per eligible event and remove the schedule at the end. Render Free does not provide a guaranteed free five-minute runtime schedule. [Render Cron](https://render.com/docs/cronjobs), [Render Free](https://render.com/docs/free).
- [ ] Open the service only for the approved demonstration. Close registration, turn off shared AI and scheduler credentials as appropriate, and record any cold start or quota interruption.
