# WorkshopOS Module 11 final system audit

**Verdict — READY FOR RELEASE PREPARATION**

The application passed isolated SQLite and JavaScript regression testing, local Chrome journeys, and two runs of the complete PostgreSQL concurrency suite. Fresh PostgreSQL migrations also passed. Production deployment still requires the staging checks below, including HTTPS, database restore and the notification scheduler. All changes are local on `feature/system-hardening`. No deployment or live service access was used.

## Scope and baseline

The clean starting tree was `abfd9a6`, the merge commit for PR #22. The unchanged archive ran 717 Django tests with 710 passes and seven PostgreSQL-only skips. The JavaScript baseline was 20 passes. The project registered all 79 Ask AI tools, comprising 44 reads and 35 writes. All original pins, migrations, business roles, and operational modules were present. Reports is a URL and query package without its own tables or an `INSTALLED_APPS` entry.

The audit used fictional data in disposable SQLite and PostgreSQL databases. The workload benchmark used a separate database from the browser. The browser intercepted non-local requests and used synthetic microphone input for the voice checks. The audit covered 24 existing migration files and 108 tracked templates, with route, query, template and business-service review supplemented by the tests below.

## Architecture

| Layer | Responsibility |
| --- | --- |
| Accounts and ownership | The custom `User` owns a `Workshop` through a one-to-one relation or acts as a Car Owner. `WorkshopCustomer.account` is an optional verified link to a customer account. The personal garage belongs to that account. A personal-to-workshop vehicle association ties a garage entry to an eligible workshop vehicle. |
| Workshop workflow | Workshop services and operating hours define booking availability. A `ServiceBooking` connects a customer account, personal vehicle, service and workshop. Conversion links one Job Card. The Job Card retains its workshop, customer and vehicle and can be assigned a workshop technician. |
| Stock and billing | A Job Card records actual part usage and stock movements. A quotation has versioned lines and a recorded decision. An issued invoice keeps its approved revision link, charge/part lines and document snapshots. Payments attach to invoices and are bounded by the outstanding balance. |
| Shared features | Notifications attach to recipients and use reauthorized target redirects. Reports aggregate operational records with Asia/Dhaka boundaries. Settings store personal preferences and workshop document defaults. |
| Assistant | Text and voice share the tool registry and scoped services. The server stores conversation state and confirmation grants. The provider receives an allowlisted projection of result data, while confirmations, finance details, and business writes remain in Django. |

## Confirmed defects and changes

| Severity | Finding and root cause | Correction and evidence |
| --- | --- | --- |
| High | Free invoice lines bypassed quotation authorization. `compare_invoice_quote()` only considered a scope increase when the billed amount was truthy. The Module 10.5 archive failed four regression assertions, including the real invoice issue endpoint. | The comparison evaluates quantity, scope, unit prices and money independently. New zero-cost work and an increase in approved free units require a revised approval. Web issuance and AI preparation and confirmation reach the same billing guard. [Quotation regressions](../quotations/test_invoice_scope.py) |
| High | For repeated lines with the same normalized description or inventory identity, total quantity, money and maximum unit price could all match while a higher rate was applied to additional units. | The comparison checks quantities at each unit-price threshold. Quantity and price reductions within the approval still pass. The regression keeps the grand total unchanged while moving a second unit to the higher rate. [Quotation regressions](../quotations/test_invoice_scope.py) |
| High | The manual inventory editor protected stock only when the submitted quantity included the previous hidden value. Other fields, including the customer billing price, could be overwritten by a stale metadata form even if the user left them alone. A row lock at POST time cannot identify what the editor originally showed. | The workshop-scoped update view binds a signed snapshot of displayed values and merges against the current locked row. Unchanged submitted fields preserve newer values. A conflicting edit to the same field is rejected with a reload message. [Inventory edit form](../inventory/forms.py) · [Regression](../inventory/tests.py) |
| Medium | PostgreSQL could lock the joined customer row while selecting the personal vehicle for a new booking. Conversion for a different vehicle of that customer can already hold the workshop lock when it needs the account row. This creates a lock-order inversion visible in the locking queries. | The initial lock names the personal vehicle row explicitly. Booking then acquires the workshop lock, rechecks and locks the customer, and validates the service and hours. The PostgreSQL race test passed twice. [Booking service](../bookings/services.py) · [PostgreSQL regression](../bookings/test_concurrency.py) |
| Medium | All ten concurrency tests checked `has_select_for_update_no_key`, which Django does not define. The skip guard would also have skipped the tests on PostgreSQL. | Changed the three decorators to `has_select_for_no_key_update`, the capability Django uses for `SELECT FOR NO KEY UPDATE`. Test assertions, lock timeouts, and application security rules stayed intact. [Job Cards](../job_cards/test_concurrency.py) · [Ask AI](../assistant/test_operational_concurrency.py) · [Bookings](../bookings/test_concurrency.py) |
| Medium | Returning-customer totals counted a customer's first job if it started earlier and merely finished during the reporting window. | A return now requires a new Job Card within the period and a Job Card before it. A first repair that spans midnight still contributes to completed and active-customer statistics. [Report queries](../reports/queries.py) · [Leap-day regression](../reports/tests.py) |
| Medium | The owner booking directory let the minimum representable date reach an Asia/Dhaka-to-UTC conversion. The local midnight falls outside the representable calendar. | The date filter rejects both unsupported endpoints. [Booking form](../bookings/forms.py) · [Regression](../bookings/tests.py) |
| Medium | Customer notification links checked recipient access but accepted targets from another workshop when an inconsistent notification pointed at a record the same customer could see there. | The resolver requires the target workshop to match the notification as well as the recipient's authorized record scopes. Invalid, removed, or unrelated targets fail closed. [Notification views](../notifications/views.py) · [Regression](../notifications/tests.py) |
| Medium | The release-like baseline reported HTTPS redirect, secure session cookie, secure CSRF cookie and HSTS warnings. There was also no environment setting for explicit trusted CSRF origins. | The release environment can enable redirects and secure cookies together, set an HSTS duration, and provide explicit trusted origins. Proxy HTTPS-header trust is a separate opt-in. A local production-like run is documented below. [Settings](../config/settings.py) |
| High | Settings replaced any explicit PostgreSQL TLS mode with `require`, discarding certificate or hostname verification chosen in the connection configuration. | PostgreSQL still requires encryption by default, while configured `verify-ca` and `verify-full` are retained. Local settings tests cover both modes, weaker modes and SQLite. [Settings](../config/settings.py) · [Settings tests](../config/test_settings.py) · [PostgreSQL TLS modes](https://www.postgresql.org/docs/current/libpq-ssl.html) |
| Low | The overview chart silently displayed the first 30 collection dates from a longer custom range. | The chart shows and labels the latest 30 dates with receipts. The Finance report and corresponding exports cover the complete range. [Report view](../reports/views.py) · [Regression](../reports/tests.py) |
| Low | Shared layouts and standalone document pages supplied no favicon. | Added a local page icon to the public, workspace and print layouts. Chrome loaded it and static collection included the file. [Favicon](../static/icons/favicon.svg) |

No Critical defect was confirmed in the tested paths. The frontend preserved working module searches and filters. Global workspace search, Users and staff-management navigation, and direct messaging remained absent.

## Module verification matrix

| Module | Verified behavior | Evidence |
| --- | --- | --- |
| Authentication and workshop onboarding | Car Owner and Workshop Owner registration, username/password validation, account-type matching, safe same-role redirects, logout, session expiry, role denial including staff/superuser flag combinations | [Accounts tests](../accounts/tests.py), [account types](../accounts/test_account_types.py), browser registration and login |
| Workshop profiles | Ownership checks, profile/edit/discovery preview routes, public field projection and hiding inactive workshops | [Workshop profile tests](../workshops/test_profiles.py), browser sweep |
| Customers and account links | Scoped name/phone search and updates, duplicate names across workshops, optional linked accounts, code preview/expiry/revocation/single redemption, walk-in history after linking | [Customer tests](../customers/tests.py), [account-link integration](../accounts/test_customer_integration.py), [redemption race](../customers/test_linking.py), [walk-in test](../quotations/test_end_to_end.py) |
| Vehicles and personal garage | Workshop owner scoping and customer-owned garage, different workshops sharing registrations, linkage and history only via authorized associations, unlinked records stay private | [Vehicle tests](../vehicles/tests.py), [isolation fixture](../workshops/test_system_isolation.py), browser |
| Services and operating hours | Create/edit and status changes, scoped pricing, normalized names, complete weekly hours, closed days and Asia/Dhaka opening windows | [Services tests](../workshops/test_services.py), [hours tests](../workshops/test_operating_hours.py), browser sweep |
| Workshop discovery and maps | Search, service filters and active listings, legal coordinates, safe map popups, location permission/failure, map fallback with external assets blocked | [Django discovery](../workshops/test_discovery.py), [JavaScript discovery](../workshops/test_discovery.mjs), browser sweep |
| Bookings | Booking request, accepted/rejected/canceled states, overlapping time windows, date checks, replay-safe conversion, notifications and customer-side visibility | [Booking tests](../bookings/tests.py), [billing journey](../bookings/test_operational_workflow.py), browser and [PostgreSQL races](../bookings/test_concurrency.py) |
| Job Cards and technicians | Search and filtering, customer/vehicle consistency, status updates, assignment and deactivated technician restrictions, estimates, notes, authorized timeline | [Job Card tests](../job_cards/tests.py), [operations tests](../job_cards/test_operations.py), browser |
| Inventory and parts | Normalized per-workshop part numbers, item edits and conflict recovery, thresholds, exact issue/return deltas, immutable unit price snapshots and transactional movements | [Inventory tests](../inventory/tests.py), [operations tests](../job_cards/test_operations.py), [AI inventory tests](../assistant/test_inventory_tools.py) |
| Quotations and approvals | Drafts, prices, flags and snapshots, rejecting and revising, online/offline approval, expiry before scheduling, stale and duplicate submissions, approval limits for work and invoicing | [Quotations tests](../quotations/tests.py), [financial approval regressions](../quotations/test_invoice_scope.py), browser |
| Invoices and payments | BDT arithmetic, draft exclusion, snapshot and print accuracy, partial/full/zero-balance invoices, reference and token uniqueness, issued-document preservation, scoped customer views | [Billing tests](../billing/tests.py), [document defaults](../workspace/tests.py), browser PDFs |
| Notifications | Recipient roles and workshop targets, repeatable events and scheduling, read filters and views, preferences, state transition alerts and rollback | [Notification tests](../notifications/tests.py), browser bell on all tested viewports |
| Reports and analytics | All eight categories, period presets and boundaries, invoice issue and receipt dates, discounts, collections, stock movements, cohort counts, quotation revisions, safe CSV and print | [Reports tests](../reports/tests.py), browser chart and print, benchmark |
| Settings | Permitted personal fields, password verification and session continuity, notification and document defaults, read-only AI metadata and session-bound chat clearing | [Workspace tests](../workspace/tests.py), browser forms |
| Repair tracking and service history | Linked customer's repairs, public updates, dates, issued invoices and completed history, private notes and technician contact details withheld | [Repair tracking tests](../job_cards/test_operations.py), [end-to-end tests](../quotations/test_end_to_end.py), browser |
| Both dashboards | Scoped live summaries, booking and quotation cards, repair history, notification counts and financial links, bounded queries and pagination | [Owner dashboard](../workshops/test_dashboard.py), [customer dashboard](../accounts/test_customer_dashboard.py), browser and benchmark |
| Voice and text Ask AI | Complete registry, local and mocked-provider operations, authorization, state and confirmation behavior, safe errors and quotas, synthetic voice lifecycle | [Tool contract](../assistant/test_registry_contract.py), [agent](../assistant/test_agent.py), [website](../assistant/test_website.py), [voice tests](../assistant/test_voice.mjs) |
| Cross-module navigation and admin | Responsive public and business routes, existing admin separate from business-role access, navigation retains functional searches, CSV downloads and print pages | Browser sweep and [authentication tests](../accounts/tests.py) |

## Data integrity and PostgreSQL

Fresh SQLite migrations completed and reported no outstanding operations. The existing populated migration suite checks the pre-operations and Module 10 upgrades, including existing account links, personal/workshop vehicle associations, operational links, historic issued invoice, payment, timeline and stock records, plus AI conversation state, grants and request counters. This module makes **no schema changes**. No previously applied migration file changed. [Migration regression suite](../job_cards/test_operations_migrations.py)

Database constraints cover primary and foreign keys, unique owner/vehicle/customer links where applicable, normalized part number uniqueness per workshop, revision uniqueness and one draft per Job Card, payment submission/reference uniqueness, notification deduplication, and field-level state and amount invariants. Stock, invoice, and payment operations use the Job Card row lock and lock the inventory row for stock changes. A booking locks its personal vehicle for overlap checks. Conversions lock the booking, its personal vehicle and the workshop before selecting or creating records. Link redemption conditionally claims the customer row and consumes the link in one transaction. Notifications are written inside the originating business transaction.

The role and same-workshop relationships enforced by model validation and scoped services are application rules, including vehicle/customer consistency, active technician eligibility, snapshot immutability, quotation approval, interval overlaps, invoice reconciliation, and payments constrained by the invoice's cumulative balance. A caller using bulk operations or direct SQL bypasses model `save()`/validation and service locks and events. The database still enforces its declared local checks and foreign keys. Restrict direct writes to authorized migrations or maintenance and validate cross-record consistency before committing them.

The PostgreSQL follow-up used Homebrew PostgreSQL 17.12 and OpenSSL 4.1.1. It created a new cluster in a unique `mktemp` directory with a temporary certificate, a private key set to mode `0600`, and a randomly generated dedicated database role with `CREATEDB` and no superuser privilege. The cluster listened only on `127.0.0.1` at an available non-default port. It accepted only TLS connections authenticated with SCRAM-SHA-256.

Before applying migrations or starting the runner, the follow-up verified Django's PostgreSQL backend, loopback address and selected port, the temporary cluster's data directory, the database marker and role, and active TLS 1.3 with `sslmode=verify-full`. The empty database applied **42 migrations** and `migrate --check` passed. Both DiscoverRunner passes created and destroyed a fresh test database. Each pass reported **10 passed, 0 failures or errors, and 0 skipped**.

| PostgreSQL scenarios | Test location | Result on each run |
| --- | --- | ---: |
| Competing inventory deductions, duplicate part submissions, concurrent payments, duplicate invoice creation and concurrent quotation approval | [`job_cards.test_concurrency`](../job_cards/test_concurrency.py) | 5 passed |
| Confirmed AI stock proposals competing for inventory and duplicate AI invoice confirmation | [`assistant.test_operational_concurrency`](../assistant/test_operational_concurrency.py) | 2 passed |
| Overlapping requests across workshops, concurrent conversion replay and booking/convert lock ordering | [`bookings.test_concurrency`](../bookings/test_concurrency.py) | 3 passed |

The temporary server, cluster directory, TLS files and credentials were removed, including after aborted preflight attempts. A separate cleanup check found no remaining task-owned directory or listener. The default Homebrew cluster, `.env`, Supabase and Gemini were untouched.

Other database coverage remains as recorded in the original audit. The two-connection account-link redemption test passed on SQLite. Dedicated PostgreSQL permutations for account linking, concurrent quotation revisions, invoice issuance against a parts update, and notification duplication were outside these ten tests.

### MacBook Air M2 disposable PostgreSQL setup

1. Use the Homebrew PostgreSQL 17 binaries and `mktemp -d` to create a fresh cluster directory. Initialize it with a protected temporary password file and `--auth-local=scram-sha-256 --auth-host=scram-sha-256`.
2. Bind the cluster to `127.0.0.1` on a free non-default port, disable Unix sockets, and allow only `hostssl` on loopback in the temporary `pg_hba.conf`. Configure a temporary certificate with `IP:127.0.0.1` in its subject alternative name and set the private key to mode `0600`. Register cleanup for both success and failure before starting the cluster. [PostgreSQL TLS server setup](https://www.postgresql.org/docs/current/ssl-tcp.html) · [Homebrew PostgreSQL 17 formula](https://formulae.brew.sh/formula/postgresql@17)
3. Provision a dedicated database and login role with `CREATEDB` and no superuser privilege. Put the disposable `DATABASE_URL` and certificate trust settings in the test process environment. Clear live Gemini settings. Verify the cluster data directory, the database's unique marker, host and port, Django's PostgreSQL backend, and active TLS with `sslmode=verify-full` before running any migration or test.
4. Run the following commands in that verified test process. The authentication test runner explicitly switches to SQLite.

   ```sh
   python manage.py migrate --noinput
   python manage.py migrate --check
   python manage.py test job_cards.test_concurrency assistant.test_operational_concurrency bookings.test_concurrency \
     --testrunner=django.test.runner.DiscoverRunner --noinput
   ```

5. Stop the temporary server and remove its task directory. Verify that the selected port and task directory are both clear.

## Money, inventory and end-to-end results

- **A — Customer journey.** A fictitious Car Owner registered, added a vehicle, discovered and booked a workshop, and received booking notifications. The owner accepted and converted the booking, assigned a technician, and diagnosed the repair. The customer rejected the original estimate and explicitly approved its revision. The workshop used one of two proposed parts, published progress, and completed the repair. The approved BDT 550 estimate was reconciled to BDT 450. Cash receipts of BDT 150 and BDT 300 settled the invoice. The customer saw the paid statement and service history. The Finance report and customer document matched, and stock moved from 10 to 9 once.
- **B — Walk-in.** An unlinked workshop customer and vehicle received an offline-approved quotation with the source and entering owner recorded. The issued invoice accepted the exact payment. The same history was hidden prior to account linking and visible only to the newly linked account afterward.
- **C — AI-assisted repair parity.** Equivalent confirmed AI and manual operations produced the same labour and part prices, rounding, parts quantity, document total and customer balance. Each path issued BDT 305.25 subtotal and BDT 300.00 after the BDT 5.25 discount. Receipts of BDT 100.25 and BDT 199.75 brought both balances to zero. Simulated Gemini calls in the website suite also exercise the assistant from booking to payment.
- **D — Multiple workshops.** Independently scoped work used duplicate names, vehicle registrations and part numbers. The isolation fixtures included a multi-linked customer, unrelated garage data, an inactive workshop and a deactivated technician. Another owner could not read or mutate the first owner's records. The linked customer could see their own history across authorized workshops. An unrelated customer could not see links, documents, timelines or notifications.
- **E — Recovery.** Tests covered repeated submissions, concurrent edits, stale confirmations and previews, incomplete forms, expired quotes and links, insufficient stock, partial and duplicate payments, and transactional rollback. The browser ran with external map requests blocked and verified synthetic transcription failure and denied microphone behavior. Mocked provider tests verified a quota error and safe network diagnostics.

The inventory sequence was verified as **10 → 7 → 5 → 6 → 10**, with signed movement quantities `3, 2, -1, -4` and no duplicate on retry. Booking estimates never posted a charge by themselves. Only the Job Card parts operation moved stock. Invoiced revenue follows `issued_at`. Collections follow individual payment timestamps, with one receipt record per partial payment. A fully discounted invoice has zero outstanding balance, is classified as paid, and creates no payment receipt. Historical unit prices and document defaults remain snapshots.

## Authorization and privacy

Role and workshop identifiers are selected server-side. Read scoping and POST confirmation were checked through browser routes, Django views, and direct trusted service/assistant calls. Tests cover anonymous requests, incorrect roles, known cross-workshop record identifiers, link revocation, CSRF, duplicate and stale operations, print views, CSV export, and private records. CSV output escapes leading formula characters for spreadsheet consumers. Notification text is generic, and opening a notification verifies both the current record access and matching workshop. Issued-document edits are blocked in application services.

Gemini tool results are projected to enumerated codes, permitted identifiers and bounded counts. Confidential invoice amounts, contact fields, notes, free text, credentials and approval operations are absent from that projection. The prompt and audio themselves are still processed by the provider if enabled. Use fictional input on the free-tier integration. No live provider authentication, production traffic, Supabase privileges or cloud DB configuration was assessed.

## Complete Ask AI verification matrix

Each row was executed with valid fictional input through `execute_tool()`, checked for an invalid extra field, checked for every schema-required field, denied to anonymous and customer actors, and denied when the requested active workshop was mismatched. The registry contract checked rendered Gemini declaration validity, local result structure and provider result filtering. Each write was actually confirmed once, and separately checked for absent approval, wrong owner, changed operation, expiry, cancellation and replay rejection. This common-path test is distinct from the category-specific record identity, arithmetic, staleness, rollback, selector ambiguity, and conversational follow-up tests described in the next section.

| Tool | Mode | Required fields exercised | Valid input, denial, provider projection | Confirmation cycle |
| --- | --- | --- | --- | --- |
| `accept_booking` | Write | No fixed schema requirement | Pass | Pass |
| `add_invoice_charge` | Write | `charge` | Pass | Pass |
| `add_quotation_line` | Write | `charge` | Pass | Pass |
| `adjust_inventory_stock` | Write | `direction`, `quantity` | Pass | Pass |
| `assign_technician` | Write | No fixed schema requirement | Pass | Pass |
| `cancel_booking` | Write | `reason` | Pass | Pass |
| `compare_monthly_collections` | Read | No fixed schema requirement | Pass | N/A |
| `convert_booking` | Write | No fixed schema requirement | Pass | Pass |
| `convert_quotation_to_draft` | Write | No fixed schema requirement | Pass | Pass |
| `correct_invoice_charge` | Write | `line_id` | Pass | Pass |
| `count_bookings` | Read | No fixed schema requirement | Pass | N/A |
| `count_customers` | Read | No fixed schema requirement | Pass | N/A |
| `count_inventory` | Read | No fixed schema requirement | Pass | N/A |
| `count_job_cards` | Read | No fixed schema requirement | Pass | N/A |
| `count_quotations` | Read | No fixed schema requirement | Pass | N/A |
| `count_technicians` | Read | No fixed schema requirement | Pass | N/A |
| `count_unread_notifications` | Read | No fixed schema requirement | Pass | N/A |
| `count_vehicles` | Read | No fixed schema requirement | Pass | N/A |
| `create_customer` | Write | `full_name`, `phone` | Pass | Pass |
| `create_inventory_item` | Write | `part_name`, `part_number` | Pass | Pass |
| `create_invoice_draft` | Write | No fixed schema requirement | Pass | Pass |
| `create_job_card` | Write | `complaint` | Pass | Pass |
| `create_quotation_draft` | Write | No fixed schema requirement | Pass | Pass |
| `create_technician` | Write | `full_name`, `phone`, `specialization` | Pass | Pass |
| `get_booking_details` | Read | No fixed schema requirement | Pass | N/A |
| `get_business_preferences` | Read | No fixed schema requirement | Pass | N/A |
| `get_collections` | Read | No fixed schema requirement | Pass | N/A |
| `get_customer_details` | Read | No fixed schema requirement | Pass | N/A |
| `get_inventory_item` | Read | No fixed schema requirement | Pass | N/A |
| `get_invoice_details` | Read | No fixed schema requirement | Pass | N/A |
| `get_invoice_payments` | Read | No fixed schema requirement | Pass | N/A |
| `get_job_card_details` | Read | No fixed schema requirement | Pass | N/A |
| `get_job_invoice` | Read | No fixed schema requirement | Pass | N/A |
| `get_job_parts` | Read | No fixed schema requirement | Pass | N/A |
| `get_job_technician` | Read | No fixed schema requirement | Pass | N/A |
| `get_low_stock_items` | Read | No fixed schema requirement | Pass | N/A |
| `get_notification_details` | Read | `notification_id` | Pass | N/A |
| `get_operational_report` | Read | No fixed schema requirement | Pass | N/A |
| `get_out_of_stock_items` | Read | No fixed schema requirement | Pass | N/A |
| `get_payment_details` | Read | `payment_id` | Pass | N/A |
| `get_quotation_details` | Read | No fixed schema requirement | Pass | N/A |
| `get_repair_timeline` | Read | No fixed schema requirement | Pass | N/A |
| `get_stock_movements` | Read | No fixed schema requirement | Pass | N/A |
| `get_technician_details` | Read | No fixed schema requirement | Pass | N/A |
| `get_vehicle_active_repairs` | Read | No fixed schema requirement | Pass | N/A |
| `get_vehicle_details` | Read | No fixed schema requirement | Pass | N/A |
| `get_vehicle_service_history` | Read | No fixed schema requirement | Pass | N/A |
| `get_workshop_summary` | Read | No fixed schema requirement | Pass | N/A |
| `issue_invoice` | Write | No fixed schema requirement | Pass | Pass |
| `list_repairs` | Read | No fixed schema requirement | Pass | N/A |
| `list_technician_jobs` | Read | No fixed schema requirement | Pass | N/A |
| `list_unread_notifications` | Read | No fixed schema requirement | Pass | N/A |
| `mark_notifications_read` | Write | No fixed schema requirement | Pass | Pass |
| `publish_customer_update` | Write | `message` | Pass | Pass |
| `record_invoice_payment` | Write | `amount`, `method` | Pass | Pass |
| `register_vehicle` | Write | `registration_number`, `make`, `model` | Pass | Pass |
| `reject_booking` | Write | `reason` | Pass | Pass |
| `revise_quotation` | Write | No fixed schema requirement | Pass | Pass |
| `search_bookings` | Read | No fixed schema requirement | Pass | N/A |
| `search_customers` | Read | No fixed schema requirement | Pass | N/A |
| `search_inventory` | Read | No fixed schema requirement | Pass | N/A |
| `search_invoices` | Read | No fixed schema requirement | Pass | N/A |
| `search_job_cards` | Read | No fixed schema requirement | Pass | N/A |
| `search_quotations` | Read | No fixed schema requirement | Pass | N/A |
| `search_technicians` | Read | No fixed schema requirement | Pass | N/A |
| `search_vehicles` | Read | No fixed schema requirement | Pass | N/A |
| `send_quotation` | Write | No fixed schema requirement | Pass | Pass |
| `set_estimated_completion` | Write | `estimated_completion` | Pass | Pass |
| `set_invoice_discount` | Write | `discount` | Pass | Pass |
| `set_job_parts` | Write | `mode`, `quantity` | Pass | Pass |
| `set_part_billing_price` | Write | `billing_unit_price` | Pass | Pass |
| `set_quotation_discount` | Write | `discount` | Pass | Pass |
| `set_technician_status` | Write | `active` | Pass | Pass |
| `update_customer` | Write | `changes` | Pass | Pass |
| `update_inventory_item` | Write | `changes` | Pass | Pass |
| `update_job_card` | Write | `changes` | Pass | Pass |
| `update_job_status` | Write | `status` | Pass | Pass |
| `update_technician` | Write | `changes` | Pass | Pass |
| `update_vehicle` | Write | `changes` | Pass | Pass |

### Conversations and Voice Mode

The category-specific tests exercise customer, vehicle, booking, Job Card, technician, inventory, quote and invoice context, repeated tool suppression, ambiguous choices, approval gating, stale operation binding, provider-safe fields and write rollback. Contextual tests use trusted IDs recovered from Django results and revalidate them against the authenticated scope. Aggregate tools and tools without record selectors have no individual identity to disambiguate. Cross-workshop selector tests and state/rollback cases cover representative tools per shared service. Distinct ambiguous prompts, mutation races and network failures for every tool remain outside the matrix. [Agent and contextual tests](../assistant/test_agent.py) · [Operational tool tests](../assistant/test_operational_tools.py) · [Workspace tools](../assistant/test_workspace_completion.py)

Chrome verified synthetic speech detection, one automatic transcript submission after silence, local response rendering and a mocked speech callback, automatic follow-up listening, explicit stop, microphone release, failure pause and resume, and permission denial. The isolated JavaScript suite covers silence and duration limits, late replies and capture cleanup. Website tests cover pending on-screen changes, stale tabs, expiring sessions, per-turn and shared provider quota controls. A physical microphone, device keyboard, provider availability, intelligibility, and real-world audio quality were outside this run.

## Browser and responsive results

Chrome completed **651 page checks** across 63 owner, 27 customer and three guest routes at 1440, 1024, 768, 430, 390, 375 and 320 px. The sweep measured horizontal document and main-content overflow, captured JavaScript errors and failed local assets, and verified the removed navigation labels stayed absent. The interactive journey checked mobile drawer, notification dropdown, keyboard focus and Escape, approval targets, form submission, report chart/filters, CSS print, native date and password controls, and the Ask AI panel. Back, refresh and a stale inventory tab kept the newer billing price. Replaying booking conversion opened the same Job Card and refreshing preserved the issued invoice. Quotation, invoice, and report PDFs were generated using the real print routes. The final sweep recorded no app JavaScript errors or failed local assets. External tile rendering and physical keyboards remain outside the browser coverage.

## Performance measurements

The disposable fixture held 10 workshops, 1,000 workshop customers, 1,500 workshop vehicles, 3,000 Job Cards, 1,000 inventory items, 500 invoices, 700 payments, 250 bookings, 300 quotations, and related garage, technician and notification records. The same migrated database was used by the archived PR #22 code and the hardening checkout. Query counts were taken from Django's database execution wrapper. Times are medians of nine warmed in-process requests or tool executions on this Mac, measured separately from query counting. They exclude browser, network and Supabase latency.

| Surface | SQL queries before → after | Median ms before → after |
| --- | ---: | ---: |
| `/workshops/dashboard/` | 20 → 20 | 11.78 → 12.29 |
| `/customer/dashboard/` | 23 → 23 | 10.72 → 11.03 |
| `/customers/` | 7 → 7 | 3.53 → 3.72 |
| `/vehicles/` | 10 → 10 | 5.33 → 5.55 |
| `/job-cards/` | 9 → 9 | 7.24 → 7.54 |
| `/inventory/` | 12 → 11 | 5.84 → 5.86 |
| `/workshops/bookings/` | 9 → 9 | 6.16 → 6.40 |
| `/invoices/` | 8 → 8 | 8.35 → 8.53 |
| `/quotations/` | 7 → 7 | 6.14 → 6.37 |
| `/customer/workshops/` | 7 → 7 | 4.53 → 4.73 |
| `/notifications/` | 6 → 6 | 4.20 → 4.20 |
| `/reports/` | 14 → 12 | 8.52 → 8.49 |
| `/reports/finance/` | 12 → 12 | 10.25 → 10.53 |
| `Finance CSV` | 10 → 10 | 7.97 → 8.08 |
| `AI search job cards` | 3 → 3 | 1.99 → 1.99 |
| `AI financial summary` | 3 → 3 | 1.23 → 1.26 |

The inventory summary now derives the stock tabs and overview from a single streamed snapshot while keeping Decimal totals. The reports overview combines three Job Card calculations in one database aggregate. The unchanged counts for the other surfaces reflect the existing scoped queries and pagination. The benchmark established fewer queries on two surfaces. Local latency varied within a small range. Finance exports still materialize per-report rows, and discovery loads candidate markers across the filtered workshop set. Large production tenant and map distributions deserve separate capacity checks.

## Verification totals and migration requirements

| Verification | Baseline | Final |
| --- | --- | --- |
| Django SQLite suite | 710 passed, 0 failed, 7 skipped, 717 total | 727 passed, 0 failed, 10 PostgreSQL-only skips, 737 total |
| PostgreSQL concurrency with DiscoverRunner | Awaiting a disposable PostgreSQL server | 10 passed, 0 failed, 0 skipped on each of two runs |
| Fresh PostgreSQL migrations | Awaiting a disposable PostgreSQL server | 42 applied, 0 failures, no outstanding migrations |
| JavaScript | 20 passed | 20 passed, 0 failed, 0 skipped |
| Browser sweep | Not measured on the archive | 651 route/width checks, no DOM overflow, page errors or missing local assets |
| Django system checks, migration consistency and syntax | Baseline source review | Passed. Fresh SQLite and populated migrations verified, no schema diff or unapplied migrations in the fresh fixture. JavaScript syntax and Git whitespace checks passed. |
| Production-like deployment settings | security.W004, security.W008, security.W012, security.W016 | security.W005, security.W021. These remaining recommendations concern HSTS on subdomains and HSTS preload. |
| Dependencies and static collection | Existing pinned environment | `pip check` passed. `collectstatic` published 164 files to an isolated temporary directory, including the favicon. |
| Alert command | Existing scheduler inspected | Ran twice against a due trial quotation and overdue repair. Exactly one expiry and one overdue notification persisted. |

Module 11 requires **no new migration**. Historical PR #22 migrations still must be present in an environment before use. Check additive migration history in the isolated database and run the populated migration regression before planning a release.

```sh
export DATABASE_URL=sqlite:///:memory:
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(64))')"
export GEMINI_API_KEY='' GEMINI_ALLOWED_WORKSHOP_IDS='' WORKSHOPOS_REQUIRE_HTTPS=False
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test --testrunner=accounts.test_runner.AuthenticationTestRunner
node --test assistant/test_voice.mjs workshops/test_discovery.mjs
find static/js -type f \( -name '*.js' -o -name '*.mjs' \) -exec node --check {} \;
git diff --check
```

## Deployment requirements

Use `DEBUG=False`, an environment-injected secret key, explicit `ALLOWED_HOSTS`, and only the additional origins needed for real cross-origin CSRF checks. Enable `WORKSHOPOS_REQUIRE_HTTPS=True` after validating end-to-end HTTPS. Set a short `WORKSHOPOS_HSTS_SECONDS` initially and increase it once HTTPS is stable. Django's checks may recommend subdomain HSTS and preload. Enable those separately after verifying every relevant hostname. If a controlled proxy terminates TLS, enable `WORKSHOPOS_TRUST_HTTPS_PROXY=True` only after verifying that it strips incoming forwarded protocol headers and sets its own. Confirm redirects, CSRF, logout and session cookies in staging. [Django deployment checklist](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/) · [Proxy SSL setting](https://docs.djangoproject.com/en/5.2/ref/settings/#secure-proxy-ssl-header)

Choose a production WSGI/ASGI server and a static serving configuration, run `collectstatic`, verify the actual database is the intended TLS endpoint, and verify restore and migration procedures with a disposable copy. Use `sslmode=verify-full` with the provider's trusted CA and matching host for server identity verification. Confirm error pages and monitoring without including secrets or private tool content. Verify pinned dependency installation in the release environment. The checkout uses Django’s fallback error pages. The public login view uses Django's authentication form and has no application-level login throttling. Check the edge or identity layer for a login rate limit before exposing the release. [PostgreSQL TLS verification](https://www.postgresql.org/docs/current/libpq-ssl.html) · [Django deployment checklist](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/)

Schedule `python manage.py check_operational_alerts` every five minutes under the application runtime. Quotation expiry is enforced even before a scheduler run. Verify scheduled invocation, attendance in logs, and one notification per event on staging with fictional records. Enable Ask AI explicitly only for permitted workshop IDs and keep API limits and provider settings in the environment.

### Final manual acceptance

1. Rehearse backup and recovery using a representative restored staging copy and verify its database identity and TLS configuration. The fresh PostgreSQL migration and the requested concurrency checks are complete.
2. On staging, check HTTPS redirects, cookies, CSRF origins, server errors and static asset loading behind the intended proxy.
3. On a physical phone, check the drawer and bell, native date/numeric/password inputs, and print/share affordances. Test microphone permission and stop/resume using fictional prompts if the owner is allowlisted.
4. Approve a quotation, add a zero-price line in an invoice draft, and verify issuance fails until revised approval. Repeat one inventory edit in two open tabs and verify the newer billing price remains.
5. Confirm the five-minute alert run and accessibility of a valid link for the intended recipient. Confirm a two-owner isolation sample and a partial/final payment reconcile with Finance CSV and printed invoices.

## Complete changed-file inventory

- [`.env.example`](../.env.example)
- [`assistant/test_inventory_tools.py`](../assistant/test_inventory_tools.py)
- [`assistant/test_operational_concurrency.py`](../assistant/test_operational_concurrency.py)
- [`assistant/test_registry_contract.py`](../assistant/test_registry_contract.py)
- [`billing/tests.py`](../billing/tests.py)
- [`bookings/forms.py`](../bookings/forms.py)
- [`bookings/services.py`](../bookings/services.py)
- [`bookings/test_concurrency.py`](../bookings/test_concurrency.py)
- [`bookings/tests.py`](../bookings/tests.py)
- [`config/settings.py`](../config/settings.py)
- [`config/test_settings.py`](../config/test_settings.py)
- [`docs/final-system-audit.md`](../docs/final-system-audit.md)
- [`inventory/forms.py`](../inventory/forms.py)
- [`inventory/queries.py`](../inventory/queries.py)
- [`inventory/tests.py`](../inventory/tests.py)
- [`inventory/views.py`](../inventory/views.py)
- [`job_cards/test_concurrency.py`](../job_cards/test_concurrency.py)
- [`job_cards/test_operations.py`](../job_cards/test_operations.py)
- [`notifications/tests.py`](../notifications/tests.py)
- [`notifications/views.py`](../notifications/views.py)
- [`quotations/services.py`](../quotations/services.py)
- [`quotations/test_end_to_end.py`](../quotations/test_end_to_end.py)
- [`quotations/test_invoice_scope.py`](../quotations/test_invoice_scope.py)
- [`reports/queries.py`](../reports/queries.py)
- [`reports/tests.py`](../reports/tests.py)
- [`reports/views.py`](../reports/views.py)
- [`static/icons/favicon.svg`](../static/icons/favicon.svg)
- [`templates/base.html`](../templates/base.html)
- [`templates/base_auth.html`](../templates/base_auth.html)
- [`templates/billing/print.html`](../templates/billing/print.html)
- [`templates/inventory/inventory_form.html`](../templates/inventory/inventory_form.html)
- [`templates/quotations/print.html`](../templates/quotations/print.html)
- [`templates/reports/report.html`](../templates/reports/report.html)
- [`workshops/test_system_isolation.py`](../workshops/test_system_isolation.py)
