# Data model

The database for the whole product: what we build now, and everything we already know will come. For whoever builds or reviews the backend. The reasons are in [plan.md](plan.md), [offline.md](offline.md) and [security.md](security.md).

## 1. How it stays modular

1. **One module, one PostgreSQL schema.** Only that module's code writes to it. Other modules use its public functions. So a module can change inside, or move out one day, without breaking the rest.
2. **Foreign keys cross modules only to a few fixed points:** restaurant, outlet, person, device, customer, dish, order, bill. Never to another module's inner tables.
3. **The whole product is designed now, but a table is created together with its feature.** An empty table that nothing uses is never tested, and is usually wrong when its day comes. What must exist from day one are the *places where later features attach*. Section 4 lists them.
4. **A new kind of something is a new row or a new value, not a new design.** So kinds are text with a check, never a fixed PostgreSQL enum.
5. **Facts are added, never overwritten:** money, stock, points, dues and "who did what" are lists of entries. A balance is their sum.
6. **Every change goes through Alembic,** and first adds, then moves, then removes. An older app version never breaks.

## 2. Rules for every table

- Every table with restaurant data has `restaurant_id`, forced row-level security, and foreign keys that include `restaurant_id`, so a row cannot point into another restaurant. Tables of one outlet also have `outlet_id`.
- IDs are UUIDv7 and made by the app that creates the record.
- Money is `bigint` paise. GST rates are whole hundredths of a percent. Quantities are whole numbers in thousandths of a unit, so 250 g and half a plate both fit. No floats.
- Times are `timestamptz` in UTC. The API sends milliseconds. Orders, bills, payments and stock entries also store their business day, and bills their date in the outlet's time zone, so nobody works them out twice.
- Rows that people edit have a `version`. An edit based on an old version is refused with a clear message.
- Things that were used are archived, not deleted, so old bills and reports still find them.
- `jsonb` only for data that we never search or add up, such as the raw answer of Razorpay.
- Large tables have an index on restaurant, outlet and business day. Their keys allow splitting them by month later.
- Supabase's Data API is off and does not expose these schemas.

**Database roles.** `kosh_migrate` owns the tables and runs Alembic. `kosh_app` reads and writes rows, owns nothing and cannot bypass row-level security. It may only add rows to `audit_log`, `credit_notes`, `day_reports` and all entry lists. A trigger refuses changes there, to an issued bill's content, and to the amount of a payment.

A request sets the restaurant for its transaction only. Lookups that happen before the restaurant is known (mobile number, pairing code, table code, webhook) go through a few narrow database functions that return only the ID needed. A sum that must not be exceeded (a refund, dues, points) is checked while its bill or customer row is locked.

## 3. Modules and their tables

"Now" is v1. "Later" is designed to fit, and created with its feature.

| Module | Now | Later |
|---|---|---|
| **core** | `commands`, `jobs`, `events`, `webhook_inbox`, `audit_log`, `checks`, `files` | `usage_entries` (what a plan counts), `support_access` |
| **identity** | `users`, `memberships`, `people`, `person_roles`, `rights`, `roles`, `role_rights`, `sign_in_codes`, `sessions`, `devices`, `pairing_codes`, `pin_tries`, `approvals` | `push_devices`, `notification_choices` |
| **restaurants** | `restaurants`, `outlets`, `gst_registrations`, `opening_hours`, `outlet_settings`, `bill_settings`, `payment_accounts`, `setup_steps`, `plans`, `subscriptions` | `subscription_invoices`, `top_ups`, `storefronts` (own web address and look), `holidays` |
| **menu** | `categories`, `dishes`, `dish_sizes`, `dish_prices`, `dish_outlets`, `add_on_groups`, `add_ons`, `dish_add_on_groups`, `tax_profiles`, `tax_rates`, `menu_imports`, `menu_import_pages` | `availability_times`, `price_rules` (happy hour, combos), `dish_texts` (languages, diet tags) |
| **floor** | `areas`, `tables`, `table_visits`, `waiter_calls`, `waiting_groups` | `reservations`, positions for a drawn floor plan |
| **orders** | `orders`, `order_lines`, `order_line_add_ons`, `order_requests`, `open_tabs` | `delivery_app_orders` (Swiggy, Zomato), `delivery_app_items` |
| **kitchen** | `stations`, `kots`, `kot_orders`, `kot_lines` | `kitchen_screens` |
| **billing** | `number_series`, `bill_numbers`, `bills`, `bill_lines`, `bill_taxes`, `bill_adjustments`, `bill_parts`, `bill_replacements`, `credit_notes`, `credit_note_lines`, `gstin_corrections` | `coupons`, `advances`, `e_invoices` |
| **payments** | `payment_requests`, `payments`, `refunds` | `payouts`, `payout_lines` (compare with the bank) |
| **cash** | `business_days`, `cash_counts`, `cash_count_notes` (how many ₹500 notes), `cash_movements`, `day_reports`, `day_additions` | `shifts` |
| **customers** | `customers`, `consents`, `loyalty_programs`, `points_entries`, `due_entries`, `customer_groups`, `contact_imports`, `feedback` | `addresses` |
| **stock** | `items`, `outlet_items`, `entries`, `count_lines`, `recipes`, `recipe_lines`, `suppliers`, `supplier_entries`, `purchase_orders`, `purchase_order_lines` | `transfers`, `transfer_lines`, `supplier_bill_scans`, `batches` (expiry, central kitchen) |
| **staff** | `employments`, `attendance`, `overtime`, `roster_weeks`, `shifts_planned`, `advances`, `pay_months`, `payslips`, `tips` | `payslip_lines` (with the first deduction that needs it), `punches`, `leave_types`, `leave_entries`, `leave_requests` |
| **promote** | `posts`, `offers`, `wordings` | `social_accounts`, `post_results`, `campaigns` |
| **ai** | `ideas`, `looks`, `conversations`, `turns`, `actions`, `calls`, `advice` | `forecasts`, `briefs`, `festivals` |
| **messaging** | `messages` | `message_templates` (once Meta approves texts), `sender_accounts` (each restaurant's own number) |
| **printing** | `printers`, `station_printers`, `print_jobs` | nothing new: a real printer uses the same jobs |
| **reports** | none: reads the others through their public functions | `sales_daily`, `dish_sales_daily`, `stock_use_daily` (when reports get slow), `exports`, `ledger_names` (Tally) |

"Hotel rooms" and "party bookings" are parked in your PRD. They would be modules of their own that create bills through `billing`.

## 4. Where later features attach

These parts exist from the first migration, so nothing has to be rebuilt.

| Later feature | What is there from day one |
|---|---|
| Swiggy, Zomato, any new way to order | `orders.channel` and `order_requests`: every order from outside waits there until someone accepts it |
| Prices per channel, happy hour | `dish_prices` has dish, size, outlet and channel. An empty outlet or channel means "everywhere" |
| Liquor and other taxes | `tax_rates` has kind (CGST, SGST, IGST, VAT, cess) and dates from and to. `bill_taxes` has one row per kind and rate |
| Liquor bills, transfers, advances with their own numbers | `number_series.kind` |
| Coupons, free dishes, tips, packing, service charge | `bill_adjustments` has a kind, a reason, a person and an approver |
| Card machines, new ways to pay | `payments.method` and `payments.provider` |
| E-invoices | `bills` keeps the customer's GSTIN, place of supply and product codes |
| Staff at several outlets with different roles | `person_roles` has person, outlet and role |
| New rights | A new row in `rights` (section 5) |
| Approval from another phone | `approvals` has "asked", "decided", "used" and how it was decided |
| Plans with limits | `subscriptions` per outlet, `plans.contents` |
| Kitchen printer | `print_jobs` and `station_printers`, with a spare printer |
| Android, or a hub in the restaurant | They send the same `commands` as a till does now |
| Other languages | Names have a main text now. `dish_texts` adds languages without touching dishes |
| Other time zones | `outlets.time_zone` |

## 5. Who may do what

"Stock" and "roster" are not roles. They are **rights** that a role can have.

| Table | Example |
|---|---|
| `rights`: the list of things that Kosh protects, one row each, grouped by module | `stock.manage`, `roster.manage`, `customers.manage`, `menu.edit`, `sales.see`, `bill.void`, `bill.discount` |
| `roles`: as many as the restaurant wants | Manager, Cashier, Captain, Chef, "Store keeper" |
| `role_rights`: which role has which right, with a limit if there is one | Cashier has `bill.discount` up to 10% |
| `person_roles`: who has which role, at which outlet | Imran is Manager in Koregaon Park and Cashier in Baner |

A new feature brings its rights as rows. No table and no old check changes. Each line of the roles screen is one right. The two discount lines there are one right with a limit.

`users` are people who sign in with a mobile number. `people` work in one restaurant. `memberships` connects them, so one owner can have two restaurants, and a manager can get or lose access without being deleted.

## 6. Orders and bills

An **order** is what the table wants. It changes all evening. A **bill** is the legal paper. It never changes. The screens show both as one "bill", so `{id}` in the addresses under `/bills` is the order.

```
order:   open -> on hold -> open -> closed
         open -> cancelled, or joined into another order

number:  given at the start -> used by a bill
                            -> given back (nothing sent, and still the newest)
                            -> cancelled, with a reason

bill:    printed -> paid, or on account     (final)
         printed -> replaced                (the order changed: a new bill, a new number)
         printed -> cancelled               (no new bill: needs approval)
         printed -> unpaid                  (at day close: GST counts)
         paid    -> refund or void          (a credit note; the bill stays)
```

- A bill is made from the order when it is printed or paid, with its own copy of names, prices, GST and totals. A later price change does not touch it.
- `number_series` belongs to an issuer (a till, or the server), a GST registration, a kind and a financial year. **The prefix is unique per GSTIN,** because two outlets in one state may share a GSTIN.
- `bill_numbers` lists every number that was given, with its state, both totals and the approver. That is also the list of cancelled numbers for the GST file.
- `bill_replacements` links old and new bills. A split can turn one bill into three.
- After a print, the first change to the order gives it a new number. Whether a manager is needed is checked when the new bill is printed or paid, against the total of the old one.
- By-hand payments keep the UPI reference, or the card's last 4 digits and code. A payment ID of Razorpay can exist only once.
- A cancelled dish says who, why, who approved it and if the food was wasted.
- A bill points to the customer and does not copy the name, so deleting a customer works. A business customer's name, address and GSTIN are copied, because the tax record needs them.

## 7. Where the numbers come from

Every sales figure uses one function, "sales of a period": paid and unpaid bills minus refunds and voids. Unpaid ones are also shown on their own line. GST reports use the same bills by date, and add the cancelled numbers. Every cash figure uses `payments`, `due_entries`, `refunds` and `cash_movements` of a business day. The Counter, Z report, dashboard, reports and Ask Kosh all call these. That is how they agree.

A sale belongs to the business day when its bill became final ([plan 4.6](plan.md#46-dates-days-and-closing)). Money belongs to the day it was received. So a bill on account counts as a sale today, and its cash counts tomorrow.

A Z report is saved as closed and never worked out again. Bills that come later go to `day_additions`.

## 8. Order of building

| Phase | Creates |
|---|---|
| 1 (built) | core (`commands`, `jobs`, `audit_log`), identity, restaurants, menu, floor, `kitchen.stations` |
| 2 (built) | orders, kitchen, billing with its number series, payments, cash, `print_jobs`, `messages`, and customers with dues and points. Also `webhook_inbox`, `checks` and `approvals` |
| 3 (built) | `order_requests`, `table_visits`, `waiter_calls`, `refunds` |
| 4 (built) | `credit_notes` with their lines and taxes, `gstin_corrections`, `files`, `consents`, `customer_groups`, `contact_imports`, `printers`, and the view `sales_entries` |
| 5 (built) | stock, staff and `posts` |
| 6 (built) | ai, `menu_imports` with their pages, `offers` and `wordings` |
| 7 | `day_additions`. `commands`, `checks` and the series of each till are already there |
| After 8 (built) | `waiting_groups`: the waitlist, January 2027 |

**Changed while building phase 2:** `kitchen.kot_orders` is new, because one kitchen ticket belongs to two bills after a split by dish. Dishes got a product code for the tax invoice (`hsn`), and people got `buzz` for the captain's phone. `events` waits until something reads it.

**Changed while building phase 3:** a payment or a payment request can now belong to an order that has no bill yet (`order_request_id`), because pickup guests pay before the counter accepts. The bill is added once, when the counter accepts. The database itself refuses a refund that is larger than what came in, however many people press at once.

**Changed while building phase 4:**

- The view `billing.sales_entries` is the "sales of a period" of section 7. A bill adds to its day, a credit note takes away from the day it was made. The database refuses credit notes that add up to more than the bill.
- An owner is also a row in `identity.people`, so "Who did what", refunds and a PIN at the till work the same for everyone.
- Deleted categories are kept (`archived_at`), because old sales still belong to them.
- `station_printers` was not needed: a printer names its station itself. `payment_accounts` came later, with migration 0011.

**Changed while building phase 5:**

- **Quantities** are whole numbers in thousandths: 1.5 kg is 1500. So sums never drift, as with money.
- Items, recipes and suppliers belong to the restaurant. How much there is, its price and its place belong to an outlet (`outlet_items`). `entries` is a list that only grows, like points and dues.
- A delivery is part of its purchase order, because v1 has one delivery for each order. So there are no tables for deliveries.
- What someone earns is one current row. An approved month keeps its own copy in `payslips`, and only "paid" can change there.
- A post waits in `posts` with the time when it goes out. Who got it is in `messages`, one row for each person.
- Old points: the clock adds a line "expired" for what nobody used in time. What was used counts against the oldest points.

**Changed while building phase 6:**

- `menu_import_pages` keeps a photo or PDF page only until it is read. Then the picture is deleted, and the dishes stay until the owner saves or cancels. So it needs no file storage online.
- `calls` is the cost log: one row for each question to Gemini, with its tokens and price. The monthly limit is checked against it.
- `actions` holds what Ask Kosh prepared, and what an undo needs. `looks` says when Kosh last looked for ideas at an outlet, so it does so once a day.
- `wordings` holds the words that Gemini wrote for an offer until the post is saved.

**Added with tips and feedback** (migration 0009):

- **A tip is no part of the bill.** `payments.amount` is everything the guest paid, and `payments.tip` is the captain's part of it. Sales, GST and dues use the amount without the tip. The drawer counts both.
- `staff.tips` says whom each tip belongs to, and with which month's pay it comes. It only grows: a void bill adds a line below zero. If that month is approved already, the tip comes with the next one. `payslips` keeps the sum and the number of bills.
- `customers.feedback` has one rating for each bill. Only fewer than 4 stars can have reasons.
- `ai.advice` holds what Gemini wrote about the last ratings of an outlet, together with a fingerprint of the facts. With new facts it no longer counts, and the page shows our own words until Gemini has written again.

**Added with own accounts** (migration 0011):

- `payments.payment_accounts` holds the restaurant's own Razorpay keys. The secret is encrypted. An account that is no longer used gets an end and loses its secret, and only one can be open. `payment_requests.account_id` says through which account the money came, so a refund goes back through the same one.
- `restaurants.outlets.google_link` is the page where guests can write a review.
- `staff.salary_accounts` says how each person gets the pay: bank, UPI or cash. The numbers are one encrypted field, so nobody can search them.
- `staff.payslips` also keeps for which days, when, how and with which reference a salary was paid.
- The setup has a sixth step, `payments`. Restaurants that had finished the step for staff do not have to go back.

**Added with the page of ratings** (migration 0010), all in `customers.feedback`:

- `is_public` is true only if the phone told the guest that everyone can read it. Older ratings stay private and do not count in the public average.
- `shows_name`: the guest ticked "Show my first name".
- `hidden` says why the owner hid the words: `insults` or `private`. The words stay in the table. The database refuses any other reason, and there is none for stars.

Each table comes with the phase that first uses it. An empty table that nothing writes to cannot be tested, and would only have to change later.

**Tests that run on every change:** every table with `restaurant_id` has its wall; each module writes only to its own schema; every migration runs on an empty database and on one with data; the sums in section 7 agree with each other.

## 9. On the till (phase 7)

The Counter keeps in the browser's own database: the menu, tables, settings and PIN checks, open orders, the bills of the last 8 days, unsent commands with their prints, its number series for this year and, from 1 March, the next one. Names and money formats are the same as on the server.

**New on the server in phase 7** (migration 0007): `core.set_aside` keeps a change that the server could not do, word for word but without keys, PINs and card details. `identity.devices` knows what still waits on each device. `identity.people` has a second form of the PIN, from which each device gets its own. `orders.orders.till_id` says which till worked on a bill last. `kitchen.kots` knows "told" and "sent late". `core.at()` is the time at the till while a late change is written, so every line has the time when it really happened.
