# WorkshopOS Voice AI faculty demonstration

Ask AI gives Workshop Owners another way to find operational information and
prepare routine changes during intake and repair work. A spoken or typed request
uses the same workshop records and validation as the rest of WorkshopOS.
Multi-turn context carries record references forward, so an owner can follow up
on a customer, job card, or part without repeating its full details.

## Architecture

Browser microphone → local speech and silence detection → Gemini audio
transcription → Gemini agent → Django function calling → workshop-scoped
database tools → Supabase PostgreSQL → assistant response → browser speech
synthesis. Text Mode enters at the Gemini agent. The demo can use SQLite.

The implementation uses Django, the Google Gen AI Python SDK, Gemini 3.1
Flash-Lite, PostgreSQL, and browser Web Audio, MediaRecorder, and Speech
Synthesis APIs. Voice Mode processes one recording and reply per turn.

## Supported functions

| Area | Functions |
| --- | --- |
| Customers | `search_customers`, `get_customer_details`, `count_customers`, `create_customer`, `update_customer` |
| Vehicles and job cards | `search_vehicles`, `search_job_cards`, `get_job_card_details`, `count_job_cards`, `create_job_card`, `update_job_card`, `update_job_status` |
| Inventory | `search_inventory`, `get_inventory_item`, `count_inventory`, `get_low_stock_items`, `get_out_of_stock_items`, `create_inventory_item`, `update_inventory_item`, `adjust_inventory_stock` |

## Five-minute sequence

Use an allowlisted fictional workshop with a seeded customer and vehicle
`DEMO-2042`, a job card for that vehicle, and an inventory item named *Demo Oil
Filter* with part number `DEMO-F01`. Start the server as described in the
[README](../README.md#voice-ai) and sign in as its Workshop Owner.

| Time | Demonstration |
| --- | --- |
| 0:00–0:40 | Open **Ask AI**. In Text Mode, ask “How many customers are registered?” Explain that the assistant reads the current workshop’s records. |
| 0:40–2:10 | Start **Voice Mode**. Say “Register a customer named Casey Example.” When asked, say “Their phone number is 202-555-0146.” Review the proposed registration and click **Confirm**. Ask “Can you find the new customer I just added?” |
| 2:10–3:15 | Ask “Find the job card for vehicle DEMO-2042.” Show its current status. Ask “Change that job card to diagnosing.” Review the proposed change, then choose **Cancel change** to demonstrate that the status stays as shown. |
| 3:15–4:30 | Ask “Show the inventory item DEMO-F01.” Read the current quantity and say “Add five more units to it.” Review the exact item and quantity, then confirm the change in the fictional database. |
| 4:30–5:00 | Show the conversation history and grounding in saved records. Summarize workshop isolation, expiring confirmations, and the automated test coverage. |

If microphone access or speech output is unavailable, use Text Mode or
**Record for review** to present the same tool and confirmation flow.

## Security and verification

Workshop Owners can access tools only for their own allowlisted workshop.
Requests require authentication and CSRF protection. Confirmation is separate
from the AI response and uses an exact, expiring, single-use approval.
Server-side credentials, scoped sessions, filtered tool results, and shared
request throttling protect the integration. Use fictional data throughout.

Release verification passed all 565 isolated Django tests and 12 JavaScript
voice tests. Django system checks and the migration dry run passed. Both
assistant migrations applied successfully to a new SQLite database. Gemini was
mocked in the automated tests.

Live contextual regression, physical microphone and playback, and PostgreSQL
concurrency checks are deferred. Browser permission, background noise, local
speech synthesis availability, and free-tier capacity can affect a live
demonstration. Credential rotation was advised earlier. Its completion has not
been independently verified.
