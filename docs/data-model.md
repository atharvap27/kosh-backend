# Data model

For whoever builds or reviews the backend. The reasons are in [plan.md](plan.md).

## Rules for every table

- All tables are in the schema `kosh`, which Supabase's Data API does not expose. The Data API is also turned off.
- Every table with restaurant data has `restaurant_id`, forced row-level security, and foreign keys that include `restaurant_id`, so a row cannot point into another restaurant.
- IDs are UUIDv7 and made by the app that creates the record.
- Money is `bigint` paise. Quantities of stock are whole grams, millilitres or pieces. No floats.
- Times are `timestamptz` in UTC. The API sends milliseconds. The business day runs from 5 am to 5 am in India.
- Two database roles: `kosh_migrate` owns the tables and runs Alembic. `kosh_app` reads and writes rows, owns nothing and cannot bypass row-level security.
- A request sets the restaurant for its transaction only. Lookups that happen before the restaurant is known (mobile number, pairing code, table code, webhook) go through a few narrow database functions that return only the ID needed.

## Tables by module

| Module | Tables | Worth knowing |
|---|---|---|
| identity | `people`, `sign_in_codes`, `office_sessions`, `devices`, `pairing_codes`, `device_sessions`, `pin_tries`, `approvals`, `audit_log`, `commands` | A mobile number is unique among owners and people with Back office access. Codes, PINs and session keys are stored only as hashes. `commands` holds each write's ID and answer |
| restaurants | `restaurants`, `outlets`, `outlet_settings`, `bill_settings`, `payment_settings`, `roles`, `role_rights`, `setup_steps`, `plan_changes` | GSTIN and state are per outlet |
| menu | `categories`, `stations`, `dishes`, `dish_sizes`, `add_ons`, `dish_add_ons`, `outlet_dishes`, `menu_imports`, `menu_import_pages` | Name, number and letters are each unique per restaurant. `outlet_dishes` holds the outlet's price, "not sold here" and "out until" |
| tables | `areas`, `tables`, `waiter_calls` | The table code is unique across all restaurants |
| orders and bills | `bill_series`, `bills`, `bill_lines`, `bill_parts`, `bill_versions`, `orders`, `order_lines`, `guest_sessions`, `open_tabs` | See "A bill" below. `bill_versions` keeps every printed version |
| kitchen | `kots`, `kot_lines` | States: held back, cooking, ready, served, cancelled |
| payments | `payment_requests`, `payments`, `refunds`, `credit_notes`, `gateway_events` | A gateway payment ID can exist once. `payments.source` is `cash`, `by-hand`, `gateway` or `simulated` |
| day close | `business_days`, `cash_counts`, `cash_movements`, `day_reports` | The Z report is saved as closed and never worked out again |
| customers | `customers`, `points_entries`, `dues`, `due_payments`, `customer_groups`, `contact_imports` | Consent is stored with time and source. Points are a list of entries, not one number |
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
open  -> on hold -> open
open  -> completed           (fully paid; frozen for good)
open  -> cancelled           (number stays used, with a reason)
open  -> number given back   (never sent, printed or paid, and still the newest)
completed -> refund or void  (a new record with a credit note)
```

- The bill keeps the rules it started with: rounding, service charge and whether GST applies.
- Each line keeps its name, price, GST rate and station from the moment it was added. A later price change does not touch it.
- `completed` also saves the totals per GST rate, so reports never recalculate old bills.

## Where the numbers come from

Every sales figure uses one function, "sales of a period": completed bills minus refunds and voids. Every cash figure uses `payments`, `due_payments`, `refunds` and `cash_movements` of a business day. The Counter, Z report, dashboard, reports and Ask Kosh all call these two. That is how they agree.

A sale belongs to the day its bill was completed. Money belongs to the day it was received. So a bill on account counts as a sale today, and its cash counts tomorrow.

## Order of building

Phase 1 creates identity, restaurants, menu, tables, `commands`, `jobs` and `files`. Each later phase adds only the tables it uses.
