# Kosh backend: the plan (phase 0)

Written 25 December 2026, improved on 26 December with your ideas from `koshpos`. No code exists yet. Prices and limits were read on 25 December and may change.

| File | What is in it |
|---|---|
| This one | What we build, in which order, what it costs, and my questions |
| [offline.md](offline.md) | What each app does without a connection |
| [security.md](security.md) | Who can do what, dangers, customer data |
| [from-koshpos.md](from-koshpos.md) | Every idea from `koshpos`: used, changed, later or dropped |
| [data-model.md](data-model.md), [function-map.md](function-map.md) | Every table, and every function with its endpoint. For the builder |

**Short of time?** Read section 4, section 8 and the questions in section 9.

## 1. What I understood

Kosh is a till system for small Indian restaurants. The four apps (Counter, Kitchen with captain, Back office, Guest) are finished, but each browser keeps its own sample data. I build the server they share.

- **One truth.** The server owns bills, money, stock and people. It works out every total again, checks every right again, and decides who did something from the sign-in. Apps only ask.
- **Live.** A change in one app shows in the others within 2 seconds.
- **The till never stops.** Billing goes on when the server, WhatsApp, Razorpay or Gemini is down. What was billed meanwhile arrives once, and is never refused.
- **Your screens stay.** They keep calling the same functions. Behind them, one build setting chooses `sample` (as today) or `live` (the server).
- **Two places, one code.** The laptop runs the backend in Docker. Online, it runs on Render with Supabase, and Vercel serves the apps. Only settings differ.
- **Nothing pretends.** Every outside service has a stand-in, and the screen says so when a stand-in did the work.
- **v1 is a complete product on test data.** It has no real customers, no real money and no automatic posting.

We build in the eight phases of your brief. After each one you try it and say yes before I go on.

## 2. Every function and where it goes

See [function-map.md](function-map.md). In short:

- Nearly every function gets one endpoint.
- Labels, small calculations and the guest's cart stay in the app.
- `onChange` becomes the live channel. It names what changed, so a screen reloads only what it shows.
- Sample controls exist only in sample mode.

**A few functions must change a little:**

| Function | Today | Needed |
|---|---|---|
| `importMenu(files)`, `readPageAgain(name)` | names of files | the files themselves |
| `approveWithManagerPin(manager, pin)` | says who agrees | also what they agree to: the action, the bill and the amount |
| `getNextBillNumber()` and `bill.number` | the number 2412 | the text "A2412" (section 4.4, question 4) |
| `recordPayment` | no UPI reference | the reference, or the card's last 4 digits and approval code (question 5) |
| `cancelSentDish` | only a reason | also the approval, and whether the food was wasted (question 6) |

All others keep their shape. The traps in some of them are solved on the server (section 6).

**A few screens change slightly in live mode.** The pickup checkout opens Razorpay's window, and messages such as "Printed" or "Sent" say what really happened when a stand-in did the work.

## 3. The data model and how the parts fit

The tables are in [data-model.md](data-model.md).

```
 Browser or Windows app
   |  /api  (through Vite on the laptop, through Vercel online)
   |  live channel (WebSocket, straight to the server, single-use ticket)
   v
 API (FastAPI) ---- PostgreSQL: the only place that holds the truth
   |                     ^
   | "something changed" | jobs are saved in the same transaction
   v                     |
 Redis  ------------> Worker (Celery) + one Beat (the clock)
                         |
                         +--> WhatsApp, Razorpay, Gemini, files, PDF prints
```

**The main choices**

| Topic | Choice | Why |
|---|---|---|
| Shape | One program with 16 modules. A module uses another only through its public functions; a test enforces this | Easy to run and change |
| Rules | Bill sums, GST, day close and stock sums are plain functions without database code | They can be tested alone |
| Bill sums | One file of cases, checked by both the TypeScript and the Python version | They stay equal to the paisa |
| Writes | Each write is a command with its own ID, made by the app. The server remembers the ID and its answer. From phase 2 on, a till also counts its commands | A double tap or retry gets the first answer again. Offline work in phase 7 sends the same commands later, so nothing is built twice |
| Two people, one table | The server locks the bill, then applies "add this dish", never "replace the whole bill" | No dish is lost |
| Things that already happened | Accepted and marked for checking, never refused ([offline.md](offline.md), section 4) | A paid bill cannot be undone by a rule |
| Restaurants apart | Two walls and a test that proves them ([security.md](security.md), section 2) | One mistake must not show another restaurant's sales |
| Live updates | WebSocket, not server-sent events | A browser allows only 6 open server-sent streams per address. On the laptop all apps share one address, so a few tabs would block each other |
| "Online" | Means the server answered in the last 10 seconds | True on a laptop without internet too |
| Four apps, one address | Each app has its own sign-in cookie, and each request says which app it comes from | Otherwise signing in to one app would mix with another |
| Windows apps | They call the server directly and keep their sign-in key in Windows' own store | Cookies do not work well there |
| Jobs | Saved in the database first, then handed to Redis. Beat looks for forgotten ones every few seconds | An empty Redis loses nothing |
| Files and prints | The server makes PDF and Excel files | Files made in the browser lose Hindi and the ₹ sign today |
| Offline (phase 7) | The Counter saves first and sends afterwards, on the web and in Windows ([offline.md](offline.md)). The bill rules it needs are already in the front end | One solution for both |
| Changes to the database | Only through Alembic. A new column comes first, the old one goes later | A till with last month's version keeps working |

**Measured on your laptop.** I ran PostgreSQL 17, Redis, OpenWA (baileys, no number linked), a worker, beat and the API in throwaway containers. At rest they used about **700 MB** of the 1.9 GB that Docker has. No change is needed. The other OpenWA engine, `whatsapp-web.js`, needs 300 MB to 3 GB alone and would not fit safely. I will measure again under load in phases 1 and 2.

## 4. My proposals for the open points

### 4.1 QR codes that a real phone can open

A setting, `KOSH_PUBLIC_URL`, holds the address for QR codes. If it is empty, the Back office address is used, as today. `start-kosh.cmd` shows the laptop's Wi-Fi address (such as `http://192.168.1.5:5171`) and offers to use it. The phone also needs a Windows firewall opening for port 5171. I will show you the exact rule and ask first.

### 4.2 Managers in the Back office

- **Giving access:** on a person's page under Staff, the owner sees a switch, "Can open the Back office". It needs a mobile number that nobody else signs in with.
- **Signing in:** the same screen and code as the owner.
- **Taking it back:** ends that person's sign-in at once, on every device.
- **Seeing who did what:** a list of changes, for owners only.
- Built in live and sample mode, with tests in both.

What opens what (your rules first, my proposals below the line):

| Right in the roles table | Opens |
|---|---|
| See sales and reports | Dashboard, sales, reports |
| Change menu and prices | Menu |
| See pay | Pay and payslips |
| Void a bill or refund | Those two actions |
| Owner only | Settings, roles, plan, access for others, Ask Kosh |
| **New row:** Manage stock and buying (Manager: yes) | Stock, recipes, suppliers, purchase orders, wastage |
| **New row:** Manage roster and attendance (Manager: yes) | Roster and attendance, without pay |
| **New row:** See customers and send offers (Manager: no) | Customers, groups, loyalty, promote |

Three more proposals:

- A manager sees only the outlet where they work, as saved on their page. The owner sees all.
- Adding people and setting PINs stays with the owner. Otherwise a manager could give themselves more rights.
- A suggestion needs the right for what it changes. A price idea needs "Change menu and prices".

I prefer new rows to hidden rules, because you can see and change them.

### 4.3 The look of the bill and the printers

The saved look (paper width, logo, footer, GST lines) and the saved printer list decide how each PDF looks and which folder it lands in, one folder per printer. The screen says "Saved as PDF", not "Printed". A real receipt printer can later replace this without touching bills.

### 4.4 Bill numbers

GST law asks for a running number of at most 16 characters that is unique in the financial year. A business may use several series ([Rule 46](https://taxinformation.cbic.gov.in/content/html/tax_repository/gst/rules/cgst_rules/active/chapter6/rule46_v1.00.html)).

My first plan had one series per outlet and a spare one for offline work. That was worse: the till had to switch in the middle of service. Now, as in `koshpos`, **each till has its own series all the time.**

1. **The look:** `KP/26-27/A2412`. The first part is your prefix (up to 9 characters; the field allows 12 today), `A` is the till, 2412 is the number. Screens say "Bill A2412" instead of "Bill 2412".
2. **Two tills can never give the same number,** with or without a connection. A till that is paired again gets a new letter.
3. **Bills that a captain or guest starts** get the letter `S`, for the server. If a till must print such a bill offline, it uses a number of its own, and the `S` number is listed as cancelled.
4. **The number shows from the start, as today.** It becomes final when the bill is printed or fully paid.
5. **An unused bill gives its number back** if it is still the newest. Any other bill that ends without a sale keeps its number, marked "cancelled" with the reason. The GST file lists these.
6. **Each outlet needs its own prefix.** Kosh fills one in, because new restaurants have none today.
7. **Credit notes** for refunds and voids have their own series.

### 4.5 When a bill changes after printing

This is your decision (OA-02). It replaces my old question 5.

- **Paid:** it never changes. A refund or a void makes a credit note. If you correct a wrong GSTIN in the reports, the correction is saved next to the bill for the GST file.
- **Printed, not paid:** the first change cancels the old number and gives a new one. The new print says "Replaces bill A2412".
- **Lower total, or cancelled without a new bill:** a manager's PIN, and both totals are saved. The same or a higher total needs none.
- **Printed again without a change:** marked "Duplicate".
- **Splitting a printed bill** works the same way. The new bills together count as the replacement.

A captain can add dishes to a printed bill. The new bill is then printed at the Counter.

### 4.6 Dates, days and closing

| What | Rule |
|---|---|
| Date on the bill | The date in India when the number becomes final (OA-01). A bill at 1:30 am on 2 May says 2 May |
| GST month | Goes by that date |
| Sales of a day | Go by the business day, which ends at 5 am, stored per outlet (question 7) |
| 1 April | Numbers start again at 1 at midnight, even though the business day is still 31 March. A bill that is not printed yet gets a number of the new year |
| Closing the day | Every printed, unpaid bill is paid, put on account or marked "unpaid" (question 8). GST counts for all of them (OA-03). Tables that are still eating move to the next day with a manager's PIN, as today |
| Cash | Each till counts its own drawer. The last till to finish closes the day. A difference needs a reason, as today |
| A till that is offline or not counted | The last till can still close the day with a manager's PIN. The report names what is missing |
| Bills that arrive after closing | They keep their day and are added under the day report as "came later". A closed day never opens again, and its printed numbers never change |
| Nobody closed the day | At 5 am a new day starts by itself. The old one waits to be counted |

### 4.7 What a bill shows, and its sums

- **On every bill:** legal name and trade name, address, GSTIN, FSSAI number, "Tax invoice", number, date and time, place of supply, dishes with quantity and price, the service code (996331) or the code of the packaged goods (HSN, question 12), GST per rate split into CGST and SGST, round off, total, and how it was paid. For a business customer also their name and GSTIN.
- **Composition scheme:** "Bill of supply" with no GST, and the sentence that the law asks for.
- **GST per dish.** You confirm the rate. Packaged drinks are separate dishes with their own rate (OA-07).
- **Order of the sums:** discount first, then GST per rate, then round off to the rupee on its own line.
- **Service charge:** only when the guest asks, on its own line, with 5% GST, as you decided. So live bills start without it. Today, once the owner switches it on, the app adds it to every dine-in bill and splits its GST over the rates of the dishes. I correct both in phase 2.
- **Test cases:** at least 150 bills in one file, checked by the TypeScript and the Python version. They include 11:59 pm on 31 March, 12:01 am and 1:30 am on 1 April, splits, and dishes with different GST rates on one bill.

### 4.8 Menu

- One menu for all outlets, with price and "not sold here" per outlet.
- **Only "Out of stock" blocks a sale.** A low stock number never does, because the count may be wrong while the food is there. It reaches all apps in 10 seconds.
- Old bills keep their name, price and GST.
- **Import with AI:** the owner sees every dish before it is saved, the unclear ones first. A missing price must be typed. GST is only suggested. The import must read 95% of dishes and prices right on 20 test menus, or we do not switch it on.

### 4.9 Payments that arrive in odd ways

- **The server records a Razorpay payment itself.** When the screen then says "record this payment", the server sees it is the same money and counts it once.
- **"Mark as paid" first, Razorpay later:** the payment changes from "by hand" to "confirmed by Razorpay". It is still one payment.
- **Money after the bill is already paid or cancelled:** saved as an extra payment, shown under "Needs you" on the dashboard, and refunded once you agree.
- **A pickup guest pays and closes the page:** the server prepared the order before asking for money, so it places the order itself.
- **Nobody accepts a paid pickup order,** for example because the restaurant is offline: after 5 minutes the money goes back by itself, and the guest sees the refund page that exists today (question 15).

## 5. Hosting and monthly cost

US dollars, before tax.

| Part | Cheapest that works (test data) | For real customers |
|---|---|---|
| API on Render | $7 (512 MB, never sleeps) | $25 (2 GB, 1 CPU) |
| Worker | $7 (beat runs inside it) | $7 |
| Beat | in the worker | $7 |
| Redis | $0 (25 MB, forgets at a restart, which does no harm here) | $10 (256 MB, saved to disk) |
| OpenWA with a 1 GB disk | not needed at first; $7.25 once you link a number | $7.25, or Meta's official service instead |
| Supabase | $0 (500 MB, pauses after a quiet week, no backups) | $25 (8 GB, daily backups kept 7 days) |
| Vercel | $0 | $20 for one person |
| **Total** | **$14, or $21.25 with WhatsApp** | **about $101** |
| Extra | | Gemini paid tier, traffic above 5 GB a month at $0.15 per GB, and a backup of every few minutes (about $100 a month, question 18) |

- **Why not $0?** Render has no free workers, and its free API sleeps after 15 minutes. The till would look offline for a minute.
- Render bills by the second, so you can stop at any time.
- Render and Supabase both go to Singapore. The region cannot be changed later.
- Supabase lets this database have 15 connections at a time in the mode we use. The API gets 5, the worker 2 and beat 1. That leaves room during a deploy, when two APIs run for a moment.
- `render.yaml` describes everything. **I create nothing that costs money before your yes.**

Sources: [Render prices](https://render.com/pricing), [Render free limits](https://render.com/docs/free), [Supabase prices](https://supabase.com/pricing), [Supabase connections](https://supabase.com/docs/guides/database/connecting-to-postgres/pooling-and-limits), [Vercel prices](https://vercel.com/pricing).

## 6. What is wrong, risky or missing

### Missing on the screens (question 12)

1. Cash paid out of the drawer is in the cash sum, but nobody can enter it.
2. Voiding a bill asks for the owner's PIN, but no screen sets one.
3. Reports list business bills with a GSTIN, but the Counter cannot enter a customer's GSTIN.
4. "Export for your accountant" says it was sent on WhatsApp, but no screen asks for the accountant's number.
5. Packaged drinks need their own product code (HSN) on the bill and in the GST file. The dish page has no field for it, and the file calls everything "restaurant service".

### Wrong on the screens (questions 14 and 15)

6. Two texts promise that the kitchen gets orders without internet. It does not ([offline.md](offline.md), section 2).
7. The web Counter cannot be opened again without internet today. Phase 7 adds this.
8. The approval window always asks for the first manager in the list. If that person is off, nobody can approve.
9. The day close says "no more bills can be added to today". Bills from an offline till can.

### Outside services

10. **Razorpay test IDs may not show.** Razorpay ended typing in a UPI ID on 28 February 2026, with exceptions. Its test page still describes `success@razorpay`, but I could not confirm that Checkout still offers it. If not, we use Razorpay's test cards in the same window. I will find out first thing in phase 2.
11. **In test mode, cancelling a Razorpay payment counts as success.** So a cancelled payment can only be tested with our stand-in.
12. **Razorpay orders cannot be cancelled**, as far as I found. That is why late payments need the rule in 4.9.
13. **OpenWA works for v1, but not for real customers.** It is free (MIT licence), active and has a ready image, and I started v0.42.0 here. But it is unofficial and mostly one person's work. It had ten releases in twelve days, some of them to close security holes, and only the newest version gets fixes. WAHA and Evolution API are the other free options and carry the same risk of a blocked number, so changing brings nothing. For real customers I suggest Meta's official service, about ₹0.12 per code according to [resellers](https://www.interakt.shop/whatsapp-business-api/whatsapp-business-api-pricing/).
14. **If WhatsApp is down, owners cannot sign in.** That is acceptable for v1. Real customers need a second way, such as email.
15. **Google may read what we send to free Gemini**, and people may review it ([terms](https://aistudio.google.com/docs/terms)). Free limits are not published, so the app must cope with "too many requests". The current model is `gemini-3.8-flash`. Its paid price doubles on 1 January 2027, to $1.50 in and $7.50 out per million tokens.
16. **Vercel's free plan is for non-commercial use only** ([terms](https://vercel.com/legal/terms)). You need the $20 plan before you sell Kosh.
17. **Vercel's preview addresses may ask for a Vercel login**, so a guest's phone could not open them. We need a separate test address (question 3).

### In the front end, solved while connecting

18. **Totals and approvals trust the browser.** The server takes the amount from its own bill and checks each approval itself ([security.md](security.md), section 3).
19. **"Undo accept" puts back all bills**, not only that order. With several devices this would wipe other people's work. The server undoes only that order, and only before the kitchen starts.
20. **People are found by name** in captain shifts and buzz settings. The server uses the signed-in person, so two people called Rahul are no problem.
21. **Loyalty is fixed at the till**, while the owner can change it in the Back office. The server uses the owner's setting.
22. **The GST file assumes 5% and Maharashtra.** It will use the real rates and state, and add credit notes and cancelled numbers.
23. **More sample shortcuts than your list.** Waste, extra stock use, busy-day factors, a supplier who confirms by himself after 20 seconds, card charges, "often ordered with", captain hints, loyalty results and a comparison for the Baner outlet are invented. Live mode works them out, or shows nothing until there is data.
24. **Joining two bills** drops the discount and points of one. The server refuses to join bills that have payments, and says why.
25. **Two tills would both print** a bill that a captain or guest asks for. The server gives the print to one of them.

### Good to know

- **Old keys:** your architecture document says that keys of the 2025 version once got into Git (database, OpenAI, SendGrid, Razorpay). If you have not cancelled them, please do. Never use them for Kosh again.
- `main` is not protected on GitHub. I will not push to it, but a protection rule would be safer.
- The Supabase tool here can change anything in your account. That is fine with test data and must be limited before real customers.
- Law and tax points here are my reading, not advice. A CA checks once before paid launch, as you decided. My list for them: a series per till, numbers that are not strictly in the order of dates when a table sits past midnight, GST on the service charge, "No GST" dishes on a normal bill, and refunds after 30 November for the year before.
- I ran the 93 `shared` tests: all pass. I have **not** run the 458 browser tests yet. That is the first step of phase 1.
- Docker still holds two older data stores, `kosh_pgdata` and `kosh_seaweed-data`. I left them alone. I kept four downloaded images that phase 1 needs, about 3 GB.

## 7. Quality targets

From your PRD, adjusted to our hosting. A phase is not finished until its targets are measured and I have shown you the numbers. "Fast" means 95 of 100 tries.

| Target | Number | How and when | Can our hosting do it? |
|---|---|---|---|
| Add a dish at the Counter | 0.1 s | Timed in the browser, phases 2 and 7 | On the laptop yes. Online **only from phase 7**, when the till saves by itself. Until then each tap travels to Singapore and back. I measure that in phase 1 |
| Search a dish | 0.15 s | Same, phase 2 | Yes, it runs in the app |
| Bill saved as PDF | 2 s | Phase 2 | Yes. Paper gets its own test when you have a printer |
| Order shows in the kitchen | 2 s | Two browsers, phase 2 | Yes |
| Three dishes ordered and sent | 10 s | Timed script, phase 2 | Yes |
| Counter opens | 5 s | Phase 2, and offline in phase 7 | Yes |
| Guest menu opens on 4G | 3 s | Slowed-down browser, phase 3 | Yes, with small photos |
| Billing without internet | 16 hours, 1,500 bills | Phase 7. A small trial already in phase 2 | Yes |
| 500 waiting changes sent | 60 s | Phase 7. Also a full day, about 10,000 changes, while billing goes on | I expect so for the 500. A full day may take 20 minutes, and nobody has to wait for it |
| Bills lost in outages | 0 | Every test of phase 7 | Yes, except a till that is destroyed while offline |
| From sign-up to the first bill | 15 minutes | Phase 4 by typing, phase 6 by photo | Yes |
| Ask Kosh answers right | 95 of 100 questions | Phase 6, 30 of them in Hinglish | I measure it. The free Gemini limit may stretch the test over several days |
| Server reachable | 99.5% a month | A check from outside, from phase 8 | **Cannot be promised.** There is one server, and the free Supabase sleeps after a quiet week. Tills bill anyway |
| Data lost if the database breaks | 5 minutes at most | Restore test, phase 8 | **No.** Free: no backup at all. $25 plan: up to a day. Bills come back from the tills, but stock, staff and menu changes do not (question 18) |
| Back after a broken database | 4 hours | The same test | Yes, once there are backups |
| 1,000 outlets | 5 bills a minute each | Phase 8 tests 20 outlets | **Not proven.** The design allows it. This hosting plan does not |

A last one needs people, not tests: a new cashier takes 10 orders alone after 30 minutes of explanation. Please try this with someone in phase 8.

## 8. The phases

The order stays. The size changes in two places: phase 2 grows a little, and phase 7 clearly.

| Phase | What | New since the first plan | Journeys at the end | Size |
|---|---|---|---|---|
| 1 | Foundation, sign-in, first online version | Isolation test, list of who did what, removing devices, travel time to Singapore | none yet | Large |
| 2 | Counter, kitchen, floor, payments, day close | A series per till, cancel and replace, approvals per action, "Needs checking" list, commands counted per till. Trial: can a browser keep 1,500 bills? | J2, J4 | Largest |
| 3 | Guest | Limits on orders, message after 5 minutes | J7 | Medium |
| 4 | Back office for the daily work | The list of who did what as a page, late bills in the day report. One more test: a refund after a complaint | J1 by typing, J6 by hand | Large |
| 5 | The rest of the Back office | none | J5 without AI | Large |
| 6 | AI | 95% tests, limits, quoted text | J1 by photo, J5, J6 and J8 with AI | Medium |
| 7 | Offline and Windows, in two steps: **7a** web Counter, captain and kitchen, **7b** Windows apps | Catching up, missing bills, taking over a table, old versions | J3 | Large, was medium |
| 8 | Final check | Restore test, load test, cleaning old data, all journeys again | all | Medium |

**Until phase 7, live mode needs a connection.** If it breaks before that, the Counter says so and stops. Sample mode stays as it is.

**The journeys.** Each one is an automatic test, and also a list for you to try by hand.

| | What happens | What can go wrong, and must be handled |
|---|---|---|
| J1 | An owner signs up with a code, photographs the menu, checks prices and GST, pairs a till and prints a first bill | The code does not come. The photo cannot be read, so they type the dishes or use Excel. No printer, so a PDF |
| J2 | A table of six. The captain seats them and sends orders, the kitchen marks them ready, the guests ask for the bill, the cashier splits it three ways: two pay by UPI, one in cash | Two people add dishes at once. A UPI payment is not confirmed, so it is marked by hand with its reference. A dish is added after printing, so the bill is replaced. The three parts must add up to the paisa |
| J3 | The internet stops at 8 pm. The Counter goes on billing and tells the kitchen by voice. At 9:30 pm it comes back, everything arrives once, and the kitchen cooks nothing twice | The browser is closed in between. The captain's phone held an order. Two tills changed one table. One bill is missing |
| J4 | At 1:30 am the drawer is ₹180 short. The cashier gives a reason, a manager closes the day, and the report reaches the owner | A table is still eating. A printed bill is unpaid. The second till is offline, and its bills come the next morning |
| J5 | Kosh says that paneer will run out by Saturday. The owner opens the purchase order, changes it and approves it. The supplier gets it on WhatsApp | Too little data for a forecast. The stock changed since the suggestion. WhatsApp is down |
| J6 | Kosh notices three dishes that one cashier cancelled after cooking. The owner opens the list of who did what and sees who approved each | A false alarm. The approval was given offline |
| J7 | A guest scans the code at table 9 and orders. The cashier accepts, and the kitchen gets it | Nobody accepts for 5 minutes. A dish ran out meanwhile. The guest left and orders from home. The guest loses the connection while sending |
| J8 | Kosh suggests a Tuesday lunch offer. The owner changes the words, approves, and downloads the poster to share | The dish is out of stock on Tuesday. The offer has ended. Kosh must never say "posted" |

Left out, because no screen exists: free staff meals (J6), and counting how often an offer code was used (J8).

## 9. My questions

"Yes to all" is enough, except for questions 10 and 18. Both can wait until before paid launch.

**Accounts and money, needed for phase 1**

| # | Question | I recommend |
|---|---|---|
| 1 | Your Supabase account has an organisation "kosh" but no project. May I create a free one called `kosh` in Singapore? | Yes |
| 2 | May I set up the $14 a month Render services at the end of phase 1? | Yes, but not now. You add the card and the keys yourself |
| 3 | May I add a second, free Vercel project as the live test address? The public address stays on sample data | Yes |

**Billing, needed for phase 2.** Numbers 5 to 10 are the open differences 2 to 7 in `OWNER-DECISIONS.md`. Difference 1 is decided.

| # | Question | I recommend |
|---|---|---|
| 4 | One series per till, so screens and paper say "Bill A2412" (4.4)? | Yes. A CA checks it later |
| 5 | Marked as paid by hand: UPI needs its 12-digit reference, and card its last 4 digits and approval code? | Yes. It stops cash from being hidden as UPI. It costs the cashier a few seconds per payment |
| 6 | Cancelling a dish that the kitchen already has needs a manager's PIN and "Was the food wasted?" | Yes |
| 7 | The business day ends at 5 am, stored per outlet? You once chose 4 am | Yes, 5 am. A field to change it can come later |
| 8 | At day close each printed, unpaid bill is paid, put on account or marked "unpaid"? | Yes. Tables that are still eating move to the next day, as now |
| 9 | Free dishes and staff meals, tips, typed-in Swiggy and Zomato orders, and liquor bills come after v1? | Yes. None of them has a screen |
| 10 | Which prices are right: ₹999, ₹2,499 and ₹4,499 (`pricing.md`), or ₹2,999, ₹2,499 and ₹2,199 (the screens)? | You decide before paid launch. v1 takes no money, so I leave the screen as it is |
| 11 | You decided that bills are in English only, but the settings have a switch for Hindi dish names. Keep it? | Keep it, off by default. English is always printed too |

**Small changes to screens**

| # | Question | I recommend |
|---|---|---|
| 12 | May I add five missing things in the existing design: "Cash paid out" in the day close, "Owner PIN" and the accountant's number in settings, a GSTIN field for a business customer, and a product code for packaged goods on the dish page? | Yes, in phases 2 and 4 |
| 13 | May I add three new rows to the roles table (4.2)? | Yes |
| 14 | Orders to the kitchen without internet: may I build "Told the kitchen", correct the two wrong texts, and leave a kitchen printer for after v1 ([offline.md](offline.md), section 2)? | Yes. And tell every restaurant to keep a phone hotspot ready |
| 15 | May I add these small things? A choice of manager in the approval window. "Take over" for a table on an offline till. The question about a missing bill. Late bills under the day report. The number of unsent items when you remove a device. A message to the guest if nobody accepts an order for 5 minutes, and the money back if a pickup order was already paid | Yes. I show you each one before I build it |

**Outside services and real customers**

| # | Question | I recommend |
|---|---|---|
| 16 | OpenWA for v1, and Meta's official service before real customers? | Yes. You need a spare SIM only when we link it, so not yet |
| 17 | You once decided that guests confirm offers themselves, not by a tick from the cashier. The screens use a tick, also for a whole imported list. Which one? | Keep the tick in v1 and save who set it and when. Offers go only to test numbers. Before real offers, the guest confirms through a link |
| 18 | Before real customers: is Singapore fine for their data, or must it stay in India? And do you want backups every few minutes for about $100 a month? | Start in Singapore with test data. Ask the lawyer about India: Supabase has Mumbai, but Render has no place in India. Daily backups are enough for a first pilot |

**Then I start phase 1, only after your yes.**
