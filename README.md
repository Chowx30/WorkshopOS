# WorkshopOS
Automotive Workshop Management &amp; Service Platform built with Django.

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
.venv/bin/python manage.py test accounts workshops customers inventory --testrunner=accounts.test_runner.AuthenticationTestRunner
```

The test runner builds temporary tables directly in in-memory SQLite. These tests
do not verify PostgreSQL-specific behavior. The My Workshop pages use the existing
one-to-one owner relationship and require no model changes or new migrations.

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
