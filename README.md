# WorkshopOS
Automotive Workshop Management &amp; Service Platform built with Django.

## Faculty demonstration and production release

- [Production deployment](docs/production-deployment.md) covers Render Free, Supabase TLS, verified migrations, backups, secrets, and alert scheduling.
- [Faculty demonstration](docs/faculty-demonstration.md) covers the fictional dataset, the workshop and car owner walkthrough, and physical device checks.
- [Final release checklist](docs/final-release-checklist.md) records local verification and the checks needed before opening the site.

## Workshop model

`workshops.Workshop` requires a name and an owner. Contact and location details are
optional, and workshops start active. Each workshop administrator can own at most
one workshop, accessible through `user.workshop`. An administrator may also have
no workshop yet. Names are not unique, so separate owners can use the same name.
The one-to-one owner field enforces database-level uniqueness, and Django protects
owners from deletion while they own a workshop.

Workshop owners must have `role="workshop_admin"`. The owner field's
`limit_choices_to` enforces this during `Workshop.full_clean()` and generated
`ModelForm` validation. Business ownership does not grant Django staff or superuser
privileges.

Future creation views must authenticate the request, check
`request.user.role == "workshop_admin"` on the server, set the owner from
`request.user` instead of submitted data, and call `full_clean()` before saving
(after assigning the owner when using a form). Django's `save()`,
`objects.create()`, bulk writes, and queryset updates do not run model validation.
Changing an existing owner's role must also preserve this invariant; the owner
relationship alone cannot enforce a role on the related user. Workshop creation is not
implemented yet.

## Workshop profiles

Workshop administrators can view My Workshop at `/workshops/` and edit it at
`/workshops/edit/`. Both pages load the workshop using `owner=request.user`;
submitted owner or workshop IDs cannot select another record. Anonymous visitors
are redirected to login, and other business roles receive 403. Numeric workshop
routes are no longer available, and there is no list, selector, creation, or deletion.

An administrator without a workshop sees a non-editable "Workshop not configured"
message on both pages. Submitting to the edit URL in this state never creates a
workshop.

The edit form accepts only name, description, phone, email, address, area, and
city. It keeps ownership and active status unchanged, validates the complete
model before saving, and requires CSRF protection. Successes and validation errors
are displayed through Django messages. Existing login redirects are unchanged;
the My Workshop sidebar link opens the profile after login. Successful edits
redirect back to `/workshops/`.

Run model and authentication tests without accessing Supabase or applying migrations:

```sh
.venv/bin/python manage.py check
.venv/bin/python manage.py test accounts workshops customers inventory vehicles job_cards --testrunner=accounts.test_runner.AuthenticationTestRunner
```

The test runner builds temporary tables directly in in-memory SQLite. My Workshop
uses the existing one-to-one owner relationship.

## Workshop services and operating hours

The Workshop Owner sidebar opens `/workshops/services/`. The directory shows
workshop-wide service counts and supports name search, category and status filters,
and pagination. `/workshops/services/add/` creates a service, and
`/workshops/services/<pk>/` and `/workshops/services/<pk>/edit/` show and edit it.
`/workshops/services/<pk>/status/` accepts a CSRF-protected POST with the intended
status. Deactivation retains the record, and reactivation makes it available again.

`WorkshopService` belongs to a workshop through a protected foreign key. Names
are unique per workshop after database trimming and case folding with `LOWER`.
Use a positive whole number of minutes for duration. Fixed and Starting from
prices require a nonnegative BDT amount. Price on inspection allows an empty price.
The owner’s account supplies the workshop for every query and write.

My Workshop shows active services and the weekly operating schedule. Use
`/workshops/hours/` to edit all seven days in Asia/Dhaka local time. Open days
require opening and closing times in the same day, with closing later than
opening. Closed days require both times to be blank. The editor saves all seven
rows together. The current status counts the opening time as open and the closing
time as closed. Until the full week is configured, the profile shows
“Operating hours not configured”. Application timestamps continue to use UTC.

Migration `workshops/0003_workshop_services_and_hours.py` adds the service and
weekday tables. It leaves existing records in place and starts both tables empty.
For a local check, run from the repository root:

```sh
source .venv/bin/activate
service_demo_dir=$(mktemp -d /tmp/workshopos-services.XXXXXX)
export DATABASE_URL="sqlite:///$service_demo_dir/demo.sqlite3"
export DEBUG=True ALLOWED_HOSTS=127.0.0.1 SECRET_KEY=local-services-demo
export GEMINI_API_KEY='' GEMINI_ALLOWED_WORKSHOP_IDS=''
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

Register a fictional owner at `/accounts/workshop/register/` and sign in as
Workshop Owner. Open Services, add a service, edit it, and deactivate and
reactivate it. Open My Workshop, enter a full week of hours, and check the
schedule and current status on the profile.

Run the isolated regression and consistency checks:

```sh
export DATABASE_URL=sqlite:///:memory:
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test --testrunner=accounts.test_runner.AuthenticationTestRunner
node --test assistant/test_voice.mjs
git diff --check
```

## Nearby workshop discovery

Workshop owners can set their location from **My Workshop → Edit Location** by
clicking the map, dragging the pin, entering coordinates, or explicitly requesting
their current location. The editor starts over Dhaka when the location is blank.
Save the profile and enable **Show in Find Workshops** to publish it. The owner
preview at `/workshops/discovery-preview/` shows the saved public fields even
while the listing is hidden. Workshop status and ownership remain separate from
the discovery setting.

Car Owners can use `/customer/workshops/` and `/customer/workshops/<pk>/` without
linking to a workshop. Only active, opted-in workshops with valid coordinates
are eligible. The directory supports name, area, city and active-service search,
category and Open Now filters, and alphabetical or nearest-first ordering.
Workshops without a full schedule remain listed and are omitted from Open Now.
Map markers follow the current page of cards. The public profile shows the
workshop contact fields, opening hours, and active services with BDT pricing.
Directions open Google Maps with the workshop as the destination.

**Customer location privacy.** Use My Location asks for a one-time position on
HTTPS or localhost. Coordinates exist only in the current page's memory. They
are used to calculate approximate straight-line distances and apply the radius
to the full filtered result set before pagination. Clear Location discards the
position. WorkshopOS sends no customer coordinates to Django, workshop owners,
or the directions link. External tile requests can reveal the approximate area
being viewed and the visitor's IP address. The map does not center on the
customer's position automatically.

Leaflet 1.9.4 and its BSD 2-Clause license are vendored in
`static/vendor/leaflet/`. Development and low-traffic demos use OpenStreetMap
standard raster tiles, visible attribution, and regular browser caching. The
map requests tiles for the current view. The directory remains usable when
tiles fail. Configure `WORKSHOP_MAP_TILE_URL`, `WORKSHOP_MAP_ATTRIBUTION`, and
`WORKSHOP_MAP_ATTRIBUTION_URL` in the process environment to switch providers.
Use a provider appropriate for the expected traffic before public deployment.
See the [OSM tile usage policy](https://operations.osmfoundation.org/policies/tiles/),
[OSM attribution and data license](https://www.openstreetmap.org/copyright), and
[Leaflet download](https://leafletjs.com/download).

Migration `workshops/0004_workshop_discovery_location.py` adds nullable
coordinates and a visibility flag that defaults to off. The migration does
not populate coordinates or promote existing workshops. Booking remains a
separate module.

For manual verification, run from the repository root:

```sh
source .venv/bin/activate
discovery_demo_dir=$(mktemp -d /tmp/workshopos-discovery.XXXXXX)
export DATABASE_URL="sqlite:///$discovery_demo_dir/demo.sqlite3"
export DEBUG=True ALLOWED_HOSTS=127.0.0.1 SECRET_KEY=local-discovery-demo
export GEMINI_API_KEY='' GEMINI_ALLOWED_WORKSHOP_IDS=''
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

Create a fictional Workshop Owner at `/accounts/workshop/register/` and a Car
Owner at `/accounts/register/`. Add a workshop location, a service, and a weekly
schedule, then enable discovery. Sign in as the Car Owner and open Find
Workshops. Try filtering, switching between List and Map, opening the public
workshop profile, and allowing and clearing your browser location.

```sh
DATABASE_URL=sqlite:///:memory: python manage.py check
DATABASE_URL=sqlite:///:memory: python manage.py makemigrations --check --dry-run
DATABASE_URL=sqlite:///:memory: python manage.py test --testrunner=accounts.test_runner.AuthenticationTestRunner
node --test assistant/test_voice.mjs workshops/test_discovery.mjs
git diff --check
```

## Service booking management

Car Owners can request an appointment from a discoverable workshop's public
profile. The booking form at `/customer/workshops/<pk>/book/` accepts an active
service and a vehicle from My Garage. It collects a required contact phone and
prefills the available account details. No prior workshop link is required.
`/customer/bookings/` lists requests and appointments, with detail and
confirmation-based cancellation at `/customer/bookings/<pk>/` and
`/customer/bookings/<pk>/cancel/`.

Bookings start Pending. A Workshop Owner can accept or reject a pending
request, and either authorized party can cancel a pending or accepted booking
through their respective workflow. Car Owners can cancel future appointments.
Rejected, Cancelled and Converted to Job Card are terminal states. Acceptance
checks the current service, workshop, future appointment and operating hours.
If the service duration changed, the owner can reject the request and explain
why the customer should rebook. The original contact details, service name,
pricing type, BDT estimate and duration stay on the booking.

Appointment times are interpreted in Asia/Dhaka and stored as aware datetimes.
The entire service must fit within operating hours. An appointment may finish
at closing. Pending and accepted bookings for the same personal vehicle cannot
overlap, including at separate workshops. Different vehicles may be booked
for the same period. The owner can review accepted appointments by day.

Workshop Owners manage requests at `/workshops/bookings/` and
`/workshops/bookings/<pk>/`. The `accept/`, `reject/`, `cancel/` and `convert/`
actions under a booking require confirmation and a CSRF-protected POST.
Conversion is a separate check-in action that creates one Pending Job Card.
It reuses a verified vehicle association when available. Otherwise the owner
must confirm the linked customer and vehicle choices or explicitly create
new records. Potential walk-in matches are flagged so owners can use the
existing account-linking flow or confirm separate records. The booking keeps
a protected one-to-one link to its Job Card and the customer sees repairs
through their existing dashboard.

The `bookings/0001_service_booking.py` migration adds one table with protected
links to the workshop, customer account, personal vehicle, service and Job Card.
Service snapshots remain available if a workshop is unpublished or its service
is deactivated. Work capacity, technician assignment and billing are outside
this module.

For local manual verification from the repository root:

```sh
source .venv/bin/activate
booking_demo_dir=$(mktemp -d /tmp/workshopos-booking.XXXXXX)
export DATABASE_URL="sqlite:///$booking_demo_dir/demo.sqlite3"
export DEBUG=True ALLOWED_HOSTS=127.0.0.1 SECRET_KEY=local-booking-demo
export GEMINI_API_KEY='' GEMINI_ALLOWED_WORKSHOP_IDS=''
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

Register a fictional Workshop Owner at `/accounts/workshop/register/` and a Car
Owner at `/accounts/register/`. As Workshop Owner, publish a location, add an
active service and set a full week of hours. As Car Owner, add a personal
vehicle, find the workshop and submit an appointment. Accept it as Workshop
Owner, confirm its conversion into a Job Card, and complete the repair. Check
the accepted request, active repair and completed history on the Car Owner
dashboard. Use separate requests to verify cancellation and rejection.

```sh
DATABASE_URL=sqlite:///:memory: python manage.py check
DATABASE_URL=sqlite:///:memory: python manage.py makemigrations --check --dry-run
DATABASE_URL=sqlite:///:memory: python manage.py test --testrunner=accounts.test_runner.AuthenticationTestRunner
node --test assistant/test_voice.mjs workshops/test_discovery.mjs
node --check static/js/booking-form.js
git diff --check
```

## Workshop operations

From **Bookings**, a Workshop Owner can accept an appointment and confirm
conversion to its single Job Card. Conversion preserves the booking reference,
pricing estimate and customer and vehicle links. Job Cards support one optional
primary technician. The technician directory includes search, specialization and
status filters, active assignments and completed job history. Deactivating a
technician keeps existing assignments and prevents new ones.

The **Parts** tab issues or returns inventory by applying the difference between
the saved and requested quantities. Set **Customer billing price (BDT)** in
inventory before first issuing an item to a job. A zero price is valid for a free
part. The separate inventory unit price still drives inventory valuation. Issued
quantities retain their original part name, number and billing price when
inventory details change. Use **View job stock history** on the inventory editor
to see recorded issues, corrections and returns.

The **Invoice** tab creates one draft per job. Draft previews include parts
already issued. Enter the agreed labour and service charges and any discount
before issuance. Booking prices are estimates and are excluded from totals until
the owner enters an approved charge. Issuance freezes the itemized invoice and
locks its job parts. Record cash, card, bKash, Nagad, bank transfer or other
manual payments against the remaining balance. Partial payments and receipts
remain in the payment history. Repair completion is independent of payment.
A zero-total issued invoice shows as Paid. **Print / Save as PDF** opens the
print layout, and the browser handles printing or saving the PDF.

The **Timeline** tab records actual repair events and accepts explicit
customer-visible updates. The linked customer can open repairs, completed
service history and issued invoices from their dashboard. Workshop assignment
and stock events, technician contact information, internal notes and inventory
valuation are private. Existing jobs can have an empty timeline until a new
event occurs. Workshop and customer dashboards show current workshop activity or
authorized customer activity, respectively.

### Models and migrations

| Migration | Additions |
| --- | --- |
| `workshops/0005_technician.py` | Workshop-owned `Technician` profiles and duplicate form submission protection |
| `inventory/0002_part_billing_price.py` | Optional customer billing price, leaving existing inventory valuation intact |
| `job_cards/0002_workshop_operations.py` | Nullable primary technician on `JobCard`, `JobPartUsage` per job and inventory item, `JobStockMovement` for quantity changes, and `JobTimelineEvent` for repair activity and progress |
| `billing/0001_initial.py` | `Invoice` per Job Card, `InvoiceLine` snapshots including issued parts, and append-only `Payment` records |

These migrations are additive. Existing technician assignments and customer
billing prices start blank, and the migration creates no historical events or
demo records. New writes use the workshop owner's identity and server-side
validation. Parts, invoice issuance and payments serialize on the Job Card.
Parts also lock the inventory row shared by manual and confirmed AI stock
adjustments. Submission tokens protect repeated parts, payments and progress
requests, and the draft preview revision protects against issuing stale amounts.
Customers can access only issued invoices associated with their currently linked,
consistent workshop and vehicle records.

### Main routes

| Audience | Routes |
| --- | --- |
| Workshop Owner | `/workshops/technicians/`, `/workshops/technicians/add/`, `/workshops/technicians/<id>/`, and its `edit/` and POST-only `status/` actions |
| Workshop Owner | `/job-cards/<id>/?tab=parts`, `?tab=timeline`, `?tab=invoice`. Submit writes to `/job-cards/<id>/parts/` and `/job-cards/<id>/progress/` |
| Workshop Owner | `/inventory/<id>/job-history/` |
| Workshop Owner | `/invoices/`, `/invoices/<id>/`, and its `edit/`, `issue/`, `payments/`, and `print/` routes. Create a draft with POST to `/invoices/create/<job-id>/` |
| Customer | `/customer/dashboard/`, `/customer/repairs/<job-id>/`, `/customer/invoices/`, `/customer/invoices/<id>/` and `/customer/invoices/<id>/print/` |

### Local checks and manual verification

Review and apply migrations to a disposable SQLite database.

```sh
ops_db_dir=$(mktemp -d /tmp/workshopos-operations.XXXXXX)
export DATABASE_URL="sqlite:///$ops_db_dir/workshopos.sqlite3"
export SECRET_KEY=fictional-local-operations-key DEBUG=True ALLOWED_HOSTS=127.0.0.1
export GEMINI_API_KEY='' GEMINI_ALLOWED_WORKSHOP_IDS=''
.venv/bin/python manage.py check
.venv/bin/python manage.py makemigrations --check --dry-run
.venv/bin/python manage.py migrate --plan
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py test --testrunner=accounts.test_runner.AuthenticationTestRunner
node --test assistant/test_voice.mjs workshops/test_discovery.mjs
find static/js -type f \( -name '*.js' -o -name '*.mjs' \) -exec node --check {} \;
git diff --check
.venv/bin/python manage.py runserver 127.0.0.1:8000
```

For the PostgreSQL concurrency tests, point `DATABASE_URL` at a disposable,
SSL-enabled local database whose role can create the Django test database, then
run `.venv/bin/python manage.py test job_cards.test_concurrency` with Django's
standard runner. The SQLite test runner skips those row-lock tests. Its migration
regression applies the full schema both to an empty file and to a populated
pre-operations database.

For a manual walkthrough, create a fictional Workshop Owner and Car Owner,
publish the workshop with a service and weekly hours, and register a personal
vehicle. Find the workshop, book the service, accept it and convert the booking.
Assign a technician, start diagnosis and repair, issue a priced part, and post a
customer-visible update. Verify the inventory balance and customer timeline.
Complete the repair, review and issue an invoice, then record a partial payment
and the remainder. Sign in as the Car Owner to check the completed service,
payment status and print layout. Repeat the layout check at 1440, 768, 390 and
320 pixels.

## Workshop customer management

`customers.WorkshopCustomer` stores walk-in customer details separately from
authentication accounts. Each record belongs to one workshop through a protected
foreign key (`workshop.customers`). Names and phone numbers may repeat, and records
are never automatically merged. Phone validation accepts 7–15 digits with common
formatting; choosing email as the preferred contact method requires an email.

The nullable `account` foreign key is reserved for a future link to an existing
customer login. These pages never create or link accounts. Deleting a linked login
sets this field to null and preserves the workshop customer record. The form
excludes workshop ownership, account links, and timestamps.

Workshop administrators can use `/customers/`, `/customers/add/`,
`/customers/<pk>/`, and `/customers/<pk>/edit/`. All queries are scoped to the
authenticated administrator's workshop. Anonymous users are redirected to login,
other business roles receive 403, and another workshop's customer IDs return 404.
An unconfigured administrator receives an informational state and cannot save.

The directory searches names, phone numbers, and email addresses within that
workshop and paginates results in groups of 20. The profile uses real customer
details and notes; vehicles, service activity, jobs, and billing show empty
placeholders until their modules exist. The existing theme and section order are
used as approved for this implementation.

Migration `customers/0001_initial.py` is generated but has not been applied to
Supabase. Inspect and apply it manually when ready:

```sh
.venv/bin/python manage.py migrate customers --plan
.venv/bin/python manage.py migrate customers
```

## Inventory management

Workshop administrators can list inventory at `/inventory/`, add an item at
`/inventory/add/`, edit it at `/inventory/<pk>/edit/`, and export matching items at
`/inventory/export/`. The module uses only the existing accounts and workshops
apps. Every lookup and filter option is scoped to `request.user.workshop`.
Other roles receive 403, anonymous visitors go to login, and cross-workshop item
IDs return 404. An administrator without a workshop gets an informational state.

`InventoryItem.workshop` is a protected foreign key with reverse access through
`workshop.inventory_items`. Part name and part number are required. Category,
brand, description, and storage location are optional. Quantities and prices
cannot be negative; target stock may be absent or zero. Part numbers are unique
within a workshop after ignoring case and surrounding spaces. Separate workshops
can use the same part number. No ownership or timestamp fields are form inputs.

Stock status is derived: zero is Out of Stock, a positive quantity at or below
the reorder level is Low Stock, and a higher quantity is In Stock. Item value is
quantity multiplied by unit price. Overview totals cover the entire workshop,
independently of filters, and use Decimal arithmetic on streamed quantity/price
values so both PostgreSQL and SQLite preserve cents without float calculations.

The directory searches part name, part number, category, and brand; it filters by
stock status, category, brand, location, and items added in the last seven days.
Name, quantity, and price sorting is available in either direction. Pagination
shows ten records and preserves query parameters. CSV export uses the same filters
and sorting, exports all matching pages, and prefixes potentially dangerous text
cells with an apostrophe to prevent spreadsheet formula execution. Stored text
is unchanged by export. Supplier and stock-movement features remain unavailable.

The inventory toolbar follows the approved reference with real stock-count badges,
compact cards, and numbered pagination. More Filters opens sorting and the recent
checkbox; the search icon submits the search and selected category/brand/location.
The top navigation search also searches inventory while preserving active filters.

Migration `inventory/0001_initial.py` is generated but has not been applied to
Supabase. Inspect and apply it manually when ready:

```sh
.venv/bin/python manage.py migrate inventory --plan
.venv/bin/python manage.py migrate inventory
```

## Job cards and vehicle management

`vehicles.Vehicle` belongs to an existing workshop customer and workshop through
protected foreign keys. It stores registration, make, model, optional year/color,
and timestamps. Registration numbers are not assumed globally unique. Model
validation rejects a customer from another workshop. The workshop dashboard and
owner sidebar link to the vehicle directory.

`job_cards.JobCard` belongs to a workshop, customer, and that customer's vehicle.
All three relationships are protected and validated together. The immutable web
reference is derived from its primary key, for example `JC-000001`. The four
statuses are Pending, Diagnosing, In Progress, and Completed. `notes` stores the
additional job notes; `completed_at` records actual completion. Completing a job
sets this timestamp, repeated saves retain it, and reopening clears it. Turnaround
is the mean of actual completion minus check-in for completed jobs with valid
recorded timestamps; without such records the UI shows "Not available yet".

Routes:

- `/job-cards/`: real overview counts, ID/customer/vehicle search, status and
  inclusive check-in date filtering, newest/oldest sorting, and ten-row pagination
  preserving parameters.
- `/job-cards/add/`: select a customer and their vehicle, record a complaint, choose
  a status, and optionally estimate completion. New-customer and vehicle-registration
  links are provided. Vehicle choices update in the browser and are revalidated
  against the selected customer on the server.
- `/job-cards/<pk>/`: vehicle/customer summaries, actual complaint/inspection/repair
  notes, status form, customer/vehicle links, and supported quick actions.
- `/job-cards/<pk>/edit/`: edit complaint, diagnosis, work description, additional
  notes, status, and estimate; customer/vehicle/workshop relationships stay fixed.
- `/job-cards/<pk>/status/`: CSRF-protected POST-only status changes.
- `/vehicles/`: workshop total, customer and vehicle search, make and year filters,
  latest active job status, and 20-row pagination that preserves filters.
- `/vehicles/add/?customer=<pk>`: optional scoped customer preselection. The default
  registration flow returns to job creation with the customer and vehicle selected.
  Registration from the directory (`source=directory`) or customer profile
  (`source=customer&customer=<pk>`) opens the resulting vehicle record.
- `/vehicles/<pk>/`: vehicle and customer details, linked active jobs, paginated
  completed service history, and a preselected Create Job Card action.
- `/vehicles/<pk>/edit/`: update registration, make, model, year, and color.
  Workshop and customer ownership are fixed.

Every route requires a logged-in `workshop_admin`. Other roles receive 403,
anonymous visitors redirect to the unchanged login flow, and cross-workshop IDs
return 404. Missing workshops show an informational state and cannot create records.
Ownership is assigned server-side; GET never changes records. The views also hide
inconsistent external records before rendering related customer information.
Customer profiles show their vehicles, open jobs, and ten most recent completed
jobs. The customer profile's Register Vehicle action preselects that customer.
Outside these ModelForms, application code must call `full_clean()` before saving:
Django's `save()`, bulk writes, and queryset updates do not run model validation,
and bulk status updates bypass completion timestamp tracking.

The vehicle management update requires no new migrations. To try it with a fresh
local database, run the following commands from the repository root:

```sh
source .venv/bin/activate
vehicle_demo_dir=$(mktemp -d /tmp/workshopos-vehicles.XXXXXX)
export DATABASE_URL="sqlite:///$vehicle_demo_dir/demo.sqlite3"
export DEBUG=True ALLOWED_HOSTS=127.0.0.1 SECRET_KEY=local-vehicle-demo GEMINI_API_KEY=''
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

Register a fictional workshop at `/accounts/workshop/register/` and sign in as
Workshop Owner. Add a customer, open `/vehicles/`, and register a vehicle. Edit
its details, then follow Create Job Card and save a job. Complete the job and
check that it appears in the vehicle's service history and on the customer profile.

Diagnosis and Repairs tabs show stored fields with edit links. Parts, Quotation,
Timeline, and Invoice display "Not available yet". Export, technician, and service
filters remain unavailable. No inventory dependency or fabricated operational data
is included. Times are explicitly displayed and entered in the existing UTC
application time zone. Both screens now follow the supplied Job Cards visual
references while preserving the shared sidebar/navbar, the four MVP statuses,
and real data. Generic vehicle icons and customer initials replace unavailable
photos. Summary cards do not invent monthly trends; unavailable features remain
explicitly marked. The status rail highlights only the current status, and its
Update Status control opens the CSRF-protected editor.

Run the complete isolated SQLite suite:

```sh
.venv/bin/python manage.py check
.venv/bin/python manage.py test accounts workshops customers inventory vehicles job_cards --testrunner=accounts.test_runner.AuthenticationTestRunner
```

The original `job_cards/0001_initial.py` migration depends on
`vehicles/0001_initial.py` and the existing Customer and Workshop migrations.
Django includes those dependencies when setting up a fresh database.

## Car Owner and Workshop Owner authentication

`/accounts/login/` keeps Django's username/password authentication and now offers
Car Owner (`customer`) and Workshop Owner (`workshop_admin`) selections. A supplied
selection must match the authenticated account's stored role. Mismatches use the
same generic error as invalid credentials and leave the session unauthenticated.
Older clients may omit the selection. The public login form still checks the
account's role before Django creates a session. Only Car Owner and Workshop Owner
accounts can sign in through this form. Safe redirect rules still apply.

Car Owner signup remains at `/accounts/register/`. The existing user creation
form validates names, username, email, and passwords, forces the customer role,
and disables Django staff/superuser flags. It creates no Workshop or
WorkshopCustomer record and returns to login with a success message.

New Workshop Owners register at `/accounts/workshop/register/`. The page validates
an owner form and a workshop profile form before writing either record. Both
records are saved inside `transaction.atomic()`, with ownership assigned only to
the newly created administrator. Full Workshop validation includes the existing
owner-role restriction and one-to-one uniqueness. Failure rolls back the new
owner; database integrity errors show a generic retry message. Privilege flags,
owner IDs, active status, and timestamps cannot be submitted through these forms.
Phone, email, address, area, and city are required for public onboarding, and
description is optional. Signup and profile editing accept the same phone formats.
Profile editing allows an empty phone number.

Workshop registration uses `owner-` and `workshop-` field prefixes so the two
email fields and other details cannot collide. Signed-in users receive 403 from
this public registration endpoint; it never attaches another workshop to an
existing account. Registration does not sign the owner in automatically. It
returns to login with the Workshop Owner choice selected, then opens
`/workshops/dashboard/` after successful authentication. Car Owners land on their
personal dashboard. The older customer welcome page remains available.
No Add Workshop action is added to the app.

All POST forms retain CSRF protection and password masking. Both signup paths
reuse the existing split authentication layout, workshop artwork, and CSS.
No model or migration changes are required. The test suite includes registration
rollback, relationship/privilege tampering, account-type mismatch, session and
redirect compatibility, and the existing six modules:

```sh
.venv/bin/python manage.py check
.venv/bin/python manage.py test --testrunner=accounts.test_runner.AuthenticationTestRunner
```

## Customer dashboard and account integration

`/customer/dashboard/` is the read-only Car Owner workspace, implemented inside
the existing accounts app (`customer_portal:dashboard`). Only authenticated users
with `role="customer"` may access it. Anonymous visitors go to login, while
Workshop Admins and reserved roles receive 403 regardless of Django privilege
flags. Car Owner login now uses this destination with the existing same-host,
same-role safe redirect checks. `/accounts/customer/welcome/` still renders its
protected welcome screen and links to the dashboard. Workshop Owners sign in to
their dashboard at `/workshops/dashboard/`.

Workshop data starts with `WorkshopCustomer.objects.filter(account=request.user)`.
Names, phone numbers, email addresses, and submitted account/customer IDs cannot
select or associate records. Vehicle and JobCard queries also require matching
customer/workshop/vehicle relationships, excluding inconsistent legacy records.
Multiple linked records and independent workshops are supported. Vehicle totals
count records, so the same registration at two workshops remains two records.
The Workshops visited card counts distinct workshops with explicitly linked
customer records, not inferred appointments or physical visits.

The dashboard displays real overview counts, vehicle records, active repairs,
current repair status, completed service history, and the five most recently
created or updated job records. Pending, Diagnosing, and In Progress are active;
Completed belongs in service history. Status indicators highlight only the
current stored status and do not imply historical transitions or percentages.
Completion dates use `completed_at` only; missing dates and estimates are labeled
as unavailable. Displayed times use the existing application time zone (UTC).
Vehicles, repairs, and history have independent, bounded pagination.

Customer-facing queries export allowlisted dictionaries rather than full model
instances. Workshop customer notes, addresses, diagnosis, work descriptions,
internal job notes, account links, and workshop owner details are not exposed.
The dashboard uses `never_cache` and is read-only. My Garage and Linked
Workshops have independent pagination alongside workshop vehicles and job records.

- `/customer/profile/` edits the signed-in Car Owner's first name, last name,
  username and email.
- `/customer/garage/`, `/customer/garage/add/`, `/customer/garage/<pk>/` and
  `/customer/garage/<pk>/edit/` manage personal vehicles independently of workshop
  visits. `/customer/garage/<pk>/associate/` explicitly pairs one of those vehicles
  with an available vehicle at a linked workshop. Each personal vehicle can have
  one associated record per workshop. A workshop record can be associated once.
- On `/customers/<pk>/`, the Workshop Owner can generate or revoke a linking
  code for an unlinked customer at their workshop. Generating a code replaces any
  earlier one. Share it privately with the customer, who enters it at
  `/customer/link/` and confirms the workshop at `/customer/link/confirm/`.
  Codes expire after 15 minutes. The database stores a keyed digest and consumes
  a code in the same transaction that links the account. The two redemption
  steps share a limit of ten requests per 15-minute window per Car Owner.
  Workshop Owners can issue up to twenty codes per window.

The existing `WorkshopCustomer.account` relationship keeps existing links valid
and permits one Car Owner to link records at multiple workshops. Vehicle
association leaves the original workshop vehicle and its job cards in place.
The `customers` and `vehicles` migration `0002` files add four tables.

To verify locally, create a disposable database from the repository root:

```sh
source .venv/bin/activate
customer_demo_dir=$(mktemp -d /tmp/workshopos-customer.XXXXXX)
export DATABASE_URL="sqlite:///$customer_demo_dir/demo.sqlite3"
export DEBUG=True ALLOWED_HOSTS=127.0.0.1 SECRET_KEY=local-customer-demo GEMINI_API_KEY='' GEMINI_ALLOWED_WORKSHOP_IDS=''
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

Register fictional Car Owner and Workshop Owner accounts. As Workshop Owner,
add a workshop customer, register their vehicle, create a Job Card, and generate
a linking code from the customer profile. As Car Owner, edit My Profile and add
a personal vehicle in My Garage. Enter the code, confirm the displayed workshop,
and associate the workshop record from the personal vehicle's detail page. The
customer dashboard shows the linked workshop and its authorized service records.

Run all modules, including dashboard tests, using the isolated SQLite runner:

```sh
DATABASE_URL=sqlite:///:memory: .venv/bin/python manage.py check
DATABASE_URL=sqlite:///:memory: .venv/bin/python manage.py test accounts workshops customers inventory vehicles job_cards assistant --testrunner=accounts.test_runner.AuthenticationTestRunner
node --test assistant/test_voice.mjs
```

To check migration consistency without accessing Supabase, use an in-process
SQLite override (this creates and applies no migrations):

```sh
DATABASE_URL=postgresql://unused:unused@127.0.0.1/unused .venv/bin/python - <<'PY'
import os
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings'
from django.conf import settings
settings.DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
import django
django.setup()
from django.core.management import call_command
call_command('makemigrations', check=True, dry_run=True)
PY
```

## Workshop Owner dashboard

`/workshops/dashboard/` (`workshops:dashboard`) is the Workshop Owner login
destination. The previous `/ui-preview/` URL redirects owners to the dashboard.
Both routes check the business role. Dashboard reads use the signed-in owner's
workshop and exclude vehicles or jobs whose related records conflict with it.

The dashboard shows customer and vehicle totals, all four job statuses, inventory
counts, and up to five recent jobs, recent customers, and inventory alerts each.
Job activity uses the latest recorded check-in, update, or completion. Zero stock
and positive stock at or below reorder level are counted separately. Quick actions
open existing intake forms, with vehicle registration and job creation enabled
when the workshop has the required customer or vehicle records.

## Core hardening

Regular model saves validate new or changed workshop ownership, customer account
links, and the workshop/customer/vehicle relationships on vehicles and jobs.
Changes to a user role, a customer's workshop, or a vehicle's owner also check
their dependent records. Django admin validates linked roles when editing a user.

Bulk writes (`update()`, `bulk_create()`, and `bulk_update()`), fixture loading,
and raw SQL bypass these save checks. The existing database foreign keys and
constraints still apply. A Django `CheckConstraint` cannot validate values from
other tables. If PostgreSQL needs to reject cross-table violations from every
writer, audit existing rows first, then evaluate composite foreign keys for the
ownership relationships and triggers for related user roles. The username
constraint enforces exact uniqueness. Case-insensitive username validation
still runs in the signup form.

Job edits and status updates lock the job row on PostgreSQL. The status action
writes only status, completion time, and the modification timestamp. The edit
form also keeps a status changed since the editor opened if the editor left the
status field at its original value. SQLite regression tests cover stale data and
field isolation. Verifying row locks, overlapping transactions, and uniqueness
error diagnostics requires a separate, disposable PostgreSQL database.

## Operational completion

### Quotations and customer approval

Open a Job Card’s **Quotation** tab to create a draft. **Quotations** in the
sidebar opens the searchable, date- and status-filtered directory. Drafts
itemize labour, services, and proposed inventory parts in BDT, with a discount,
validity, terms, and customer-visible remarks. When issued, a quotation
preserves its lines and the workshop, customer, vehicle, and job details as
they appeared at sending. Both roles can print the document or save it as a PDF.

- The linked recipient can explicitly approve or reject a pending quotation in
  the customer portal. Only the intended, still-linked customer can decide
  online. For an unlinked walk-in, the owner can record a verified in-person,
  phone, or written decision. The record retains the source, actor, timestamp,
  and optional rejection reason.
- A pending quotation can be withdrawn or expire. Changes to issued terms use
  a new draft revision. Sending it supersedes the preceding revision and
  preserves the earlier document and decision history. An expired, withdrawn,
  or superseded version cannot accept a decision.
- While the latest issued quotation lacks approval, diagnosis and inspection
  can continue. Starting the repair, completing it, and increasing issued parts
  require approval. Jobs with no issued quotation retain the existing workflow.
- Drafting, sending, and approving estimates leave stock unchanged. Issue or
  return physical parts through the Job Card **Parts** tab. **Reconcile invoice
  draft** uses actual parts and adds the approved labour and service lines once.
  The owner reviews differences and issues the invoice separately. An increase
  beyond an approved line’s scope, quantity, unit price, or value, or an increase
  in the invoice total, requires a fresh approval. Issued invoices preserve
  their snapshots and payment history.

### Notifications, reports, and settings

- **Notifications** shows recent items and unread counts in the navbar. The
  center supports read/unread filters, individual and bulk read actions, and
  access-checked links. Booking, quotation, repair, billing, and inventory
  events use stable event keys. Notifications are in-app and optional
  categories can be managed per account.
- **Reports** provides owner-only finance, jobs, technicians, inventory, bookings,
  quotations, and customers reports with date filters, print views, and CSV
  export. Reports use Asia/Dhaka business dates. Invoice totals follow the issue
  date. Collections follow each payment timestamp, including partial payments.
  Outstanding balances and current workload and stock are labeled as current.
  Quotation reporting uses the latest issued revision in the selected period
  per Job Card. Technician measurements use recorded assignments and job
  completion times. Inventory value uses stock cost and billed parts use
  issued invoice lines.
- **Settings** provides permitted account details, Django password changes, and
  in-app preferences for both roles. Owners can open the existing workshop
  profile, hours, and service settings. Document defaults supply new quotation
  validity and terms and new invoice footer and payment instructions. Owners
  enabled for Ask AI can choose an interface and spoken replies preference, or
  clear the current browser’s conversation and pending proposal. Voice recording
  still requires an explicit start.

| Routes | Access |
| --- | --- |
| `/quotations/`, `/quotations/<id>/`, `/quotations/<id>/print/` | Owner’s workshop and the authorized recipient’s portal |
| `/quotations/create/<job_id>/`, `/quotations/<id>/edit/` | Workshop owner |
| `/quotations/<id>/<action>/` | Owner operations or the recipient’s approve/reject actions, as applicable |
| `/notifications/`, `/notifications/<id>/`, `/notifications/<id>/read/`, `/notifications/read/` | Current account, with target access checked on open |
| `/reports/`, `/reports/<category>/`, `/reports/<category>/csv/`, `/reports/<category>/print/` | Workshop owner |
| `/settings/`, `/settings/<section>/`, `/settings/assistant/clear/` | Signed-in role with section-specific access |

### Migrations and scheduled alerts

Apply the additive migrations in a local or staging database before using the
new pages. `quotations/0001` creates `Quotation` and `QuotationLine`.
`notifications/0001` creates `Notification`. `workspace/0001` creates
`AccountPreferences` and `DocumentDefaults`. `billing/0002` adds the invoice
footer and payment instruction snapshots, `billing/0003` links an invoice to
its quotation revision, and `job_cards/0003` adds quotation timeline event types.

For a fresh local browser session, run these commands from the repository with
its virtual environment active. Use a different temporary filename for an
independent run. Populate the database with fictional workshop and customer
records before opening the owner and customer pages.

```sh
export DATABASE_URL="sqlite:///$(mktemp /tmp/workshopos-10-5.XXXXXX)"
export SECRET_KEY=workshopos-local-fictional-fixture
export GEMINI_API_KEY='' GEMINI_ALLOWED_WORKSHOP_IDS=''
python manage.py migrate --plan
python manage.py migrate --noinput
python manage.py check_operational_alerts
DEBUG=True ALLOWED_HOSTS=127.0.0.1,localhost python manage.py runserver 127.0.0.1:8000
```

To record quotation expiries and overdue repairs in a running environment,
schedule `python manage.py check_operational_alerts` every five minutes using
the application’s existing runtime environment and database. The command is
idempotent and requires only a scheduler such as cron. One overdue notification
is recorded per job and estimate; a later estimate can produce a new alert.
Expired quotations stop accepting decisions as soon as their validity ends,
even before the next scheduled run.

For a repeatable local verification of the full journey and the populated
database upgrade, run:

```sh
DATABASE_URL=sqlite:///:memory: python manage.py test quotations job_cards.test_operations_migrations --testrunner=accounts.test_runner.AuthenticationTestRunner
```

## Voice AI

**Ask AI** lets Workshop Owners use English text or voice for daily operations.
The assistant registers 79 tools, including all 63 from Module 10. It remembers
authorized customers, vehicles, bookings, technicians, Job Cards, inventory
items, invoices, payments, quotations, and notifications in the current user,
session and workshop. When a
record is missing or ownership changes, the assistant discards the stale reference.
Ambiguous results ask the owner to identify the specific record.

Voice Mode processes one utterance at a time. Local speech and silence detection
ends each recording. Gemini transcribes that recording, the agent handles the
text command, and the browser speaks the reply before listening again. This is a
turn-based interface rather than a live audio stream.

```mermaid
flowchart LR
    Mic["Browser microphone"] --> Detection["Local speech and silence detection"]
    Detection --> Transcribe["Gemini audio transcription"]
    Transcribe --> Agent["Gemini agent"]
    Agent --> Tools["Django function calling and workshop-scoped tools"]
    Tools <--> DB["Supabase PostgreSQL"]
    Tools --> Agent
    Agent --> Response["Assistant response"]
    Response --> TTS["Browser speech synthesis"]
```

Typed commands and recognized transcripts enter the same agent. Common requests
such as a daily report, a vehicle count, and pending bookings use local Django
queries. Other commands use Gemini with a locally selected tool subset. Uncertain
requests can use the full catalog in the same generation without a routing call.
Local results and write previews avoid additional generations where possible.
Local development can use SQLite in place of PostgreSQL.

### Local setup

1. Create a virtual environment and install the pinned dependencies.

   ```sh
   python3 -m venv .venv
   source .venv/bin/activate
   python -m pip install -r requirements.txt
   ```

2. Use [.env.example](.env.example) as the configuration template. Store values
   in the server environment or an ignored local `.env` file.

   | Variable | Purpose |
   | --- | --- |
   | `SECRET_KEY` | A generated Django secret |
   | `DATABASE_URL` | A PostgreSQL connection URL or an isolated SQLite URL for a fictional demo |
   | `GEMINI_API_KEY` | Your Google AI Studio development key |
   | `GEMINI_MODEL` | Defaults to `gemini-3.1-flash-lite` |
   | `GEMINI_ALLOWED_WORKSHOP_IDS` | Comma-separated IDs of workshops explicitly enabled for the fictional demo |
   | `GEMINI_MAX_API_REQUESTS` | Text generations per turn. Defaults to four and can be set up to six. |
   | `GEMINI_MAX_TOOL_CALLS` | Tool calls per turn. Defaults to six and can be set up to twelve. |
   | `GEMINI_WEB_REQUESTS_PER_MINUTE` | Shared website provider budget. Defaults to eight requests per minute. |
   | `DEBUG` and `ALLOWED_HOSTS` | Local development settings. The terminal assistant requires `DEBUG=True`. |

   The allowlist is empty by default. Use a separate database with fictional data
   for demonstrations. This example applies migrations to SQLite.

   ```sh
   export DATABASE_URL=sqlite:////tmp/workshopos-voice-demo.sqlite3
   python manage.py migrate
   python manage.py runserver
   ```

   The assistant migrations are `assistant/0001_initial` for expiring write
   confirmations and `assistant/0002_website_conversations` for session-scoped
   conversations and the shared request counter. Module 10 adds no migration.
   Apply the existing Workshop Operations migrations before using its tools.

3. Sign in as the owner of an allowlisted workshop. Open **Ask AI** on the
   dashboard or another workshop page. Microphone access requires localhost
   or HTTPS and browser permission.

### Using Ask AI

- In **Text Mode**, type a command and choose **Send**. Use **Record for review**
  to edit a transcript before submitting it.
- In **Voice Mode**, choose **Start Voice Mode**, speak, and wait for the reply.
  The microphone is released during processing and speech playback. Choose
  **Resume Voice Mode** or edit the transcript if a recoverable error pauses
  listening. Voice output uses an available local English browser voice.
- Reads return scoped results. Writes show the exact proposed operation and
  expiration. Choose **Confirm** to commit or **Cancel change** to discard.
  Approvals expire after ten minutes, can be used once, and are revalidated
  before writes. Voice input cannot approve a write.

For local debugging, the same agent is available through
`python manage.py assistant_chat --username USERNAME`.

### Tool registry

| Module | Capabilities and registered tools |
| --- | --- |
| Customers (5) | Search and count, view a profile, register a customer, and edit permitted fields. `search_customers`, `get_customer_details`, `count_customers`, `create_customer`, `update_customer` |
| Vehicles (7) | Search and count workshop vehicles, view a vehicle and its repairs, register it to an existing customer, or edit permitted details. `search_vehicles`, `get_vehicle_details`, `count_vehicles`, `register_vehicle`, `update_vehicle`, `get_vehicle_service_history`, `get_vehicle_active_repairs` |
| Bookings (7) | Search and count by day, range and status, view appointments, accept, reject, cancel, or convert an accepted booking. `search_bookings`, `get_booking_details`, `count_bookings`, `accept_booking`, `reject_booking`, `cancel_booking`, `convert_booking` |
| Technicians (8) | Search by specialization and workload, count active technicians, view profiles and assigned jobs, and manage profiles or assignments. `search_technicians`, `get_technician_details`, `count_technicians`, `list_technician_jobs`, `create_technician`, `update_technician`, `set_technician_status`, `assign_technician` |
| Job Cards and repairs (11) | Search, count, edit status or estimates, view recent events and assignments, list overdue or completed jobs, and publish in-app updates. `search_job_cards`, `get_job_card_details`, `count_job_cards`, `create_job_card`, `update_job_card`, `update_job_status`, `list_repairs`, `get_job_technician`, `get_repair_timeline`, `publish_customer_update`, `set_estimated_completion` |
| Inventory and parts (12) | Search inventory and stock alerts, record stock adjustments or job parts movements, and update customer billing prices. `search_inventory`, `get_inventory_item`, `count_inventory`, `get_low_stock_items`, `get_out_of_stock_items`, `create_inventory_item`, `update_inventory_item`, `adjust_inventory_stock`, `get_job_parts`, `set_job_parts`, `get_stock_movements`, `set_part_billing_price` |
| Invoices (8) | Find invoices by payment status, preview by job or invoice, create drafts, add or correct charges, set discounts, and issue. `search_invoices`, `get_invoice_details`, `get_job_invoice`, `create_invoice_draft`, `add_invoice_charge`, `correct_invoice_charge`, `set_invoice_discount`, `issue_invoice` |
| Payments (3) | View recorded payments and balances, or record received payments in full or part. `get_invoice_payments`, `get_payment_details`, `record_invoice_payment` |
| Reports (2) | View workshop activity and collections by period or payment method, using Asia/Dhaka calendar boundaries. `get_workshop_summary`, `get_collections` |
| Quotations (9) | Find, count, and review estimates, create or revise a draft, add charges and proposed parts, set discounts, send, or reconcile into an invoice draft. `search_quotations`, `count_quotations`, `get_quotation_details`, `create_quotation_draft`, `add_quotation_line`, `set_quotation_discount`, `send_quotation`, `revise_quotation`, `convert_quotation_to_draft` |
| Notifications (4) | List, count, and inspect unread items, and propose a read-state change. `list_unread_notifications`, `count_unread_notifications`, `get_notification_details`, `mark_notifications_read` |
| Operational reports (2) | View detailed operational reports and compare collections in the current and previous month. `get_operational_report`, `compare_monthly_collections` |
| Business preferences (1) | View safe document-default metadata. `get_business_preferences` |

### Example commands

- “Find a pending booking.” Then “Accept that booking” and “Convert that booking.”
  Review and confirm each change. When the panel lists multiple conversion
  options, use “Convert booking BK-… with customer 12 and vehicle 34” with the
  shown choices. Use `new` only when listed. Append `separate records` only when
  you have reviewed a possible match and intend to create separate records.
- “Find an electrical technician with the fewest active jobs.” Workload is a
  recommendation. Ask separately to assign a technician and confirm the change.
- “Add two oil filters to this job,” “Change the issued quantity to two,” and
  “Return one filter” propose different stock changes. If customer billing price
  is missing, set and confirm it separately before issuing the part.
- “Publish a customer-visible update on this job.” The update is shown in
  WorkshopOS. Keep diagnostic and other internal content in the job's notes.
- “Show the bill for this job,” “Add 1,500 taka labour to the draft,” and
  “Issue this invoice.” Django calculates all totals. An estimated booking
  price becomes a charge only after the owner explicitly enters it.
- “Record 200 taka received in cash for this invoice,” or “Record the remaining
  amount received by card.” Payments are records of money already received.
  If you need a transaction reference, use text in the form
  `Record 200 cash for invoice INV-000001 reference EXAMPLE123` or use the
  invoice payment page. Keep references out of microphone commands.
- “Give me today's workshop report,” “How much did we collect this month?”
  and “Which customers have outstanding invoices?” See invoiced amounts,
  receipts, and remaining balances separately. Workload comes from assigned
  jobs and does not establish physical availability.
- “How many quotations are waiting for approval?”, “Compare this month’s
  collections with last month,” and “Show my unread notifications” use scoped
  records. Online and offline quotation decisions are made in the website forms.

### Limits and privacy

Voice Mode uses local audio-level and speech-band detection. Its defaults are
400 ms of speech, 1.5 seconds of end silence, a 30-second recording or idle limit,
and a five-minute session limit. Background voices and some noises can interrupt
detection. Switch to **Record for review** if needed.

Each turn defaults to four generation requests and six tool calls. Configure
`GEMINI_MAX_API_REQUESTS` up to six and `GEMINI_MAX_TOOL_CALLS` up to twelve.
The website shares a budget of eight requests per minute by default, configurable
through `GEMINI_WEB_REQUESTS_PER_MINUTE`. The Google AI Studio project quota also
applies. Check quota availability in the project before the demonstration.
[Gemini API rate limits](https://ai.google.dev/gemini-api/docs/rate-limits)

Use only fictional records, speech, and prompts with the free-tier project.
Google may use free-tier request content for product improvement under its
terms. The API key and approval tokens stay on the server. CSRF checks,
workshop-scoped tools, session isolation, and filtered tool responses protect
data access. Retrieved record names, private notes, raw invoice breakdowns,
stored payment references and confirmation payloads stay in Django's local
result handling.
Audio is sent for transcription, processed in memory and excluded from
conversation storage. Speak fictional data without private references or
credentials. Logout clears the session conversation. Django’s `clearsessions`
command removes expired sessions and their conversation data.
[Gemini API terms](https://ai.google.dev/gemini-api/terms)

### Automated checks

Run the Django checks and tests against isolated SQLite. The test runner uses
in-memory tables, and Gemini calls are mocked.

```sh
DATABASE_URL=sqlite:///:memory: python manage.py check
DATABASE_URL=sqlite:///:memory: python manage.py makemigrations --check --dry-run
DATABASE_URL=sqlite:///:memory: python manage.py test --testrunner=accounts.test_runner.AuthenticationTestRunner
find static/js -type f \( -name '*.js' -o -name '*.mjs' \) -exec node --check {} \;
node --test assistant/test_voice.mjs workshops/test_discovery.mjs
git diff --check
```

For row-lock verification, use an SSL-enabled disposable PostgreSQL database
with a role allowed to create a Django test database. With its local
`DATABASE_URL` exported, run the standard runner with
`.venv/bin/python manage.py test job_cards.test_concurrency assistant.test_operational_concurrency`.
SQLite skips these PostgreSQL row-lock tests. The assistant suite uses a mocked
Gemini SDK for the booking-to-paid-invoice workflow.

See the [faculty demonstration guide](docs/voice-ai-demo.md) for a five-minute
walkthrough with fictional records.
