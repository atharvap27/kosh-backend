# Data model

For whoever builds or reviews the backend. The reasons are in [plan.md](plan.md), [offline.md](offline.md) and [security.md](security.md).

## Rules for every table

- All tables are in the schema `kosh`, which Supabase's Data API does not expose. The Data API is also turned off.
- Every table with restaurant data has `restaurant_id`, forced row-level security, and foreign keys that include `restaurant_id`, so a row cannot point into another restaurant.
- IDs are UUIDv7 and made by the app that creates the record.
- Money is `bigint` paise. Quantities of stock are whole grams, millilitres or pieces. No floats.
- Times are `timestamptz` in UTC. The API sends milliseconds. `outlets.day_ends_at` says when the business day ends (5 am). A bill also stores its India date and its business day, so nobody works them out twice.
- Two database roles: `kosh_migrate` owns the tables and runs Alembic. `kosh_app` reads and writes rows, owns nothing and cannot bypass row-level security.
- `kosh_app` may only add rows to `audit_log`, `credit_notes` and `day_reports`. A trigger refuses changes there, to a bill that is final, and to the amount of a payment.
- A sum that must not be exceeded (a refund, dues, points) is checked while its bill or customer row is locked.
- A request sets the restaurant for its transaction only. Lookups that happen before the restaurant is known (mobile number, pairing code, table code, webhook) go through a few narrow database functions that return only the ID needed.

## Tables by module

| Module | Tables | Worth knowing |
|---|---|---|
| identity | `people`, `sign_in_codes`, `office_sessions`, `devices`, `pairing_codes`, `device_sessions`, `pin_tries`, `approvals`, `audit_log`, `commands` | A mobile number is unique among owners and people with Back office access. Codes, PINs and session keys are stored only as hashes. `commands` holds each write's ID and answer, and for tills the running number, the person, the approver, the till's time and the app version. `devices` holds the till's letter, its last command and bill number, its unsent count and when it was last seen. `approvals` holds the action, bill and amount, and when it was used |
| restaurants | `restaurants`, `outlets`, `outlet_settings`, `bill_settings`, `payment_settings`, `roles`, `role_rights`, `setup_steps`, `plan_changes` | GSTIN, state, GST scheme and the end of the day are per outlet |
| menu | `categories`, `stations`, `dishes`, `dish_sizes`, `add_ons`, `dish_add_ons`, `outlet_dishes`, `menu_imports`, `menu_import_pages` | Name, number and letters are each unique per restaurant. `outlet_dishes` holds the outlet's price, "not sold here" and "out until" |
| tables | `areas`, `tables`, `waiter_calls` | The table code is unique across all restaurants |
| orders and bills | `bill_series`, `bill_numbers`, `bills`, `bill_lines`, `bill_parts`, `bill_replacements`, `checks`, `gstin_corrections`, `orders`, `order_lines`, `guest_sessions`, `open_tabs` | See "A bill" below. `bill_series` has one row per till (or the server), kind and financial year. `bill_numbers` lists every number that was given, with its bill or the reason it was cancelled, both totals and the approver. `bill_replacements` links an old bill to its new ones. `checks` is the "Needs checking" list |
| kitchen | `kots`, `kot_lines` | States: held back, cooking, ready, served, cancelled. A line that was cancelled says if the food was wasted. A KOT may say "told by voice" or "sent late" |
| payments | `payment_requests`, `payments`, `refunds`, `credit_notes`, `gateway_events` | A gateway payment ID can exist once. `payments.source` is `cash`, `by-hand`, `gateway` or `simulated`. By-hand payments keep the UPI reference, or the card's last 4 digits and code |
| day close | `business_days`, `cash_counts`, `cash_movements`, `day_reports`, `day_additions` | A cash count belongs to a till. The Z report is saved as closed and never worked out again. Bills that come later go to `day_additions` |
| customers | `customers`, `consents`, `points_entries`, `dues`, `due_payments`, `customer_groups`, `contact_imports` | A consent has a purpose, a yes or no, who, when and how. Points are a list of entries, not one number. Bills point to the customer and do not copy the name, so deleting works. A business customer's name and GSTIN are copied, because the tax record needs them |
| stock | `stock_items`, `stock_movements`, `stock_counts`, `stock_count_lines`, `recipes`, `recipe_lines`, `suppliers`, `supplier_payments`, `purchase_orders`, `purchase_order_lines` | Stock is the sum of its movements. Wastage is a kind of movement |
| staff | `attendance`, `roster_weeks`, `shifts`, `pay_months`, `payslips`, `advances` | An approved month is locked |
| promote | `offers`, `posts` | |
| AI | `ideas`, `conversations`, `turns`, `actions`, `ai_usage` | An action holds what to do, who approved it and how to undo it |
| messaging | `messages` | State: waiting, sent, failed, expired, or "stand-in" |
| printing | `printers`, `print_jobs` | |
| shared | `jobs`, `files` | `jobs` is written in the same transaction as the change |
| reports | none | Reads the other modules through their public functions |

## A bill

```
open    -> on hold -> open
open    -> printed           (the number and date are final)
open    -> number given back (never sent, printed or paid, and still the newest)
open    -> cancelled         (the number stays used, with a reason)
printed -> cancelled         (changed: new bills replace it; or no new bill: approval)
printed or open -> completed (fully paid or on account; frozen for good)
printed -> unpaid            (at day close; frozen, GST counts)
completed -> refund or void  (a new record with a credit note)
```

- The first change after a print cancels the old number and gives a new one. Further changes before the next print keep the new one. The manager's approval is checked when the new bill is printed or paid, against the total of the old one.

- The bill keeps the rules it started with: rounding, service charge and whether GST applies.
- Each line keeps its name, price, GST rate and station from the moment it was added. A later price change does not touch it.
- `completed` also saves the totals per GST rate and product code, so reports never recalculate old bills.
- A corrected GSTIN goes to `gstin_corrections`. The bill stays as it was.

## Where the numbers come from

Every sales figure uses one function, "sales of a period": completed and unpaid bills minus refunds and voids. Unpaid ones are also shown on their own line. GST reports use the same bills by India date, and add the cancelled numbers. Every cash figure uses `payments`, `due_payments`, `refunds` and `cash_movements` of a business day. The Counter, Z report, dashboard, reports and Ask Kosh all call these two. That is how they agree.

A sale belongs to the business day when its bill became final ([plan 4.6](plan.md#46-dates-days-and-closing)). Money belongs to the day it was received. So a bill on account counts as a sale today, and its cash counts tomorrow.

## Order of building

Phase 1 creates identity, restaurants, menu, tables, `commands`, `jobs` and `files`. Phase 2 creates `bill_series`, `bill_numbers`, `bill_replacements` and `checks`, so phase 7 needs almost no new tables. Each other phase adds only what it uses.

## On the till (phase 7)

The Counter keeps in the browser's own database: the menu, tables, settings and PIN checks, open bills, the bills of the last 8 days, unsent commands with their prints, its bill series for this year and, from 1 March, the next one.
