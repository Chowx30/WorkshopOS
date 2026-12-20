# WorkshopOS faculty demonstration

Use the stable fictional `faculty-dhaka-v1` dataset for the walkthrough. It contains Tejgaon Motor Lab and Uttara Hybrid Studio, two active discoverable Dhaka workshops with separate Workshop Owner accounts and separate Car Owner accounts. Prices and payments in the app are in BDT. Fictional contact details use reserved example.com addresses.

## Prepare the data

The dataset contains two personal garage vehicles and linked workshop vehicles, two technicians, six services, 14 weekly shift records, 10 bookings, 10 Job Cards, and six inventory items representing in-stock, low-stock and out-of-stock conditions. It includes customer-visible updates, stock movements, draft and sent quotations, a retained declined decision with revised approval, draft invoices and issued invoices with partial and full payments. Both workshops have service history, notification events, report data, account preferences and document defaults.

| Account | Role and workshop |
| --- | --- |
| `faculty12_tejgaon_owner` | Workshop Owner, Tejgaon Motor Lab |
| `faculty12_uttara_owner` | Workshop Owner, Uttara Hybrid Studio |
| `faculty12_car_owner` | Car Owner linked through the Tejgaon booking and repair |
| `faculty12_second_car` | Car Owner linked through the Uttara booking and repair |

Run migrations before seeding. Start on a disposable database. Run against the shared Supabase project only after Ibrahim approves the exact target and backup. The command verifies the database, creates all records in one transaction, and aborts on an unexpected conflict. It preserves Northstar Auto Service and other existing workshops. On a successful rerun the command returns the existing workshop IDs and leaves data, passwords and schedules as they are.

Create an owner-only JSON file outside the project by using a private password manager or entering four unique passwords of at least 16 characters through a non-echoing prompt. Replace the destination with a private path. The following example refuses to replace an existing file.

```sh
umask 077
export DEMO_PASSWORD_FILE=/absolute/private/path/faculty12-passwords.json
python - <<'PY'
import getpass
import json
import os

keys = ('tejgaon_owner', 'uttara_owner', 'customer_one', 'customer_two')
with open(os.environ['DEMO_PASSWORD_FILE'], 'x') as handle:
    json.dump({key: getpass.getpass(f'{key} password: ') for key in keys}, handle)
PY
```

For the approved remote target, follow the secure environment and verified migration steps in the [production deployment guide](production-deployment.md). Then run the seed plan and apply it against the independently verified target.

```sh
python manage.py seed_faculty_demo --engine postgresql --host "$TARGET_HOST" \
  --port "$TARGET_PORT" --name "$TARGET_DB" --role "$TARGET_ROLE" --allow-remote --dry-run
python manage.py seed_faculty_demo --engine postgresql --host "$TARGET_HOST" \
  --port "$TARGET_PORT" --name "$TARGET_DB" --role "$TARGET_ROLE" --allow-remote \
  --apply --password-file "$DEMO_PASSWORD_FILE"
```

Use `--engine sqlite --name /absolute/path/to/disposable.sqlite3` for a local SQLite run. On an authorized database, rerun with `--dry-run` to confirm the manifest and record ownership. Store the four passwords securely for the session and remove the temporary file. Supply only verified fictional workshop IDs to `GEMINI_ALLOWED_WORKSHOP_IDS`, after reviewing the two seeded shops and agreeing which will use live AI. Registration never grants AI access.

## Walkthrough

1. Open the approved HTTPS URL once at the start. If Render is asleep, allow roughly a minute for the first request. Use separate browser profiles for the two roles to keep sessions independent.
2. Sign in as a Car Owner, open Personal Garage, and find the Tejgaon or Uttara workshop in discovery. Show its service, hours, and map. For a fresh end-to-end trip, submit a booking with an available time. Show self-registration only during a supervised window using `WORKSHOPOS_REGISTRATION=customers`, then close it again.
3. As the matching Workshop Owner, accept the booking, convert it into one Job Card, and assign a technician. Change the work to diagnosis, add an update, create a BDT quotation with labor and a part, and issue it.
4. As the customer, review pricing and approve the quotation. Back in the workshop, issue a part against the Job Card, verify the stock delta, update the repair timeline, mark it completed and issue the invoice. Compare the approved quote with actual work and amounts on the invoice.
5. Record a partial payment, confirm the remaining balance and payment history, then record the final payment. Show that the customer can see only their own repair, invoice, and service history. Open the notification menu, finance reports, and print views.
6. From the owner session, use Ask AI to count customers or summarize the job queue. Use an explicit name first, then ask a follow-up such as “What is their vehicle?” to exercise references with fictional records. Preview a write, show its confirmation, and cancel it. If intentionally demonstrating a confirmed write, use a fresh disposable fixture or a dedicated approved fictional record. Compare a second workshop's view to confirm isolation.
7. Run the alert check manually if showing expired quotations or overdue repairs. Seed or prepare those conditions in a disposable rehearsal before the event, then verify notifications once. Use prepared seed states for the rest of the walkthrough if time or connectivity is limited.

## Physical HTTPS, map and microphone rehearsal

On an actual Android or iOS phone and the demo laptop, open the authorized HTTPS hostname. Try owner and customer navigation, the mobile side drawer, native date and amount fields, notification menu, discovery map and attribution, print preview, portrait and landscape. Use the list if tiles are unavailable.

In Ask AI, test microphone denial, grant permission, start Voice Mode, speak only fictional short prompts and verify transcription, reply playback and continued listening. Pause at a confirmation, test explicit resume after a mocked or naturally recoverable network error, and exit while the microphone is active. Check the browser's microphone indicator turns off. Try another browser if speech synthesis or microphone permission behaves differently. Local automated browser verification uses synthetic audio and mocked transcription and speech output.

Check AI Studio's actual model availability and free quota before practice. If the provider returns quota exhaustion, keep AI paused and use the app's dashboard, reports and existing fictional states. A blank provider key leaves the native Django demonstration available. Keep provider billing off and avoid real names, contact details or voice recordings containing private information. [Render Free behavior](https://render.com/docs/free), [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing), [Gemini rate limits](https://ai.google.dev/gemini-api/docs/rate-limits).
