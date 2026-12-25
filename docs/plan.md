# Kosh backend: the plan (phase 0)

Written 25 December 2026. No code exists yet. Prices and limits were read on that day and may change.

Two more files belong to this plan: [function-map.md](function-map.md) (every service function and its endpoint) and [data-model.md](data-model.md) (every table).

## 1. What I understood

Kosh is a till system for small Indian restaurants. The four apps (Counter, Kitchen with captain, Back office, Guest) are finished, but each browser keeps its own sample data. I build the server they share.

- **One truth.** The server owns bills, money, stock and people. It works out every total again, checks every right again, and decides who did something from the sign-in. Apps only ask.
- **Live.** A change in one app shows in the others within 2 seconds.
- **The till never stops.** Billing goes on when the server, WhatsApp, Razorpay or Gemini is down. What was billed meanwhile arrives once.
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

**Two functions must change a little**, because they pass only file *names* today and the server needs the files:

| Function | Today | Needed |
|---|---|---|
| `importMenu(files)` | list of names | list of files |
| `readPageAgain(name)` | works on a name | same, but the server must have kept the page |

`pairDevice`, `recordPayment`, `approveWithManagerPin` and all others keep their shape. The traps in some of them are solved on the server (section 6).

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
| Writes | Each write is a command with its own ID, made by the app. The server remembers the ID and its answer | A double tap or retry gets the first answer again. Phase 7 sends the same commands later |
| Two people, one table | The server locks the bill, then applies "add this dish", never "replace the whole bill" | No dish is lost |
| Restaurants apart | Every table has a restaurant ID, every query filters by it, and PostgreSQL refuses rows of other restaurants | Two walls, not one |
| Live updates | WebSocket, not server-sent events | A browser allows only 6 open server-sent streams per address. On the laptop all apps share one address, so a few tabs would block each other |
| "Online" | Means the server answered in the last few seconds | True on a laptop without internet too |
| Four apps, one address | Each app has its own sign-in cookie, and each request says which app it comes from | Otherwise signing in to one app would mix with another |
| Windows apps | They call the server directly and keep their sign-in key in Windows' own store | Cookies do not work well there |
| Jobs | Saved in the database first, then handed to Redis. Beat looks for forgotten ones every few seconds | An empty Redis loses nothing |
| Files and prints | The server makes PDF and Excel files | Files made in the browser lose Hindi and the ₹ sign today |
| Offline (phase 7) | The Counter keeps its open bills and unsent commands in the browser's database, on the web and in Windows. The bill rules it needs are already in the front end | One solution for both |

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

Two more proposals:

- Adding people and setting PINs stays with the owner. Otherwise a manager could give themselves more rights.
- A suggestion needs the right for what it changes. A price idea needs "Change menu and prices".

I prefer new rows to hidden rules, because you can see and change them.

### 4.3 The look of the bill and the printers

The saved look (paper width, logo, footer, GST lines) and the saved printer list decide how each PDF looks and which folder it lands in, one folder per printer. The screen says "Saved as PDF", not "Printed". A real receipt printer can later replace this without touching bills.

### 4.4 Bill numbers

GST law asks for a running number of at most 16 characters that is unique in the financial year. A business may use several series ([Rule 46](https://taxinformation.cbic.gov.in/content/html/tax_repository/gst/rules/cgst_rules/active/chapter6/rule46_v1.00.html)).

1. **One series per outlet**, such as `KP/26-27/2412`. The server gives the number when the bill starts, as the screens show today. Two tills can never get the same one.
2. **An unused bill gives its number back** only if it is still the newest and nothing was sent, printed or paid.
3. **Any other bill that ends without a sale** (deleted, or joined into another) keeps its number, marked "cancelled" with the reason. The GST file lists these.
4. **Each till has its own spare series for offline work**, such as `KP/26-27/1000012`. So two tills without a connection cannot clash either.
5. **Numbers start again at 1 on 1 April**, and the year in the prefix changes by itself.
6. **Each outlet needs its own prefix**, up to 9 characters. Kosh fills in one, because new restaurants have none today.
7. **Refunds and voids of paid bills** get a credit note from their own series. The paid bill never changes.

### 4.5 Payments that arrive in odd ways

- **The server records a Razorpay payment itself.** When the screen then says "record this payment", the server sees it is the same money and counts it once.
- **"Mark as paid" first, Razorpay later:** the payment changes from "by hand" to "confirmed by Razorpay". It is still one payment.
- **Money after the bill is already paid or cancelled:** saved as an extra payment, shown under "needs you" on the dashboard, and refunded once you agree.
- **A pickup guest pays and closes the page:** the server prepared the order before asking for money, so it places the order itself.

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
| Extra | | Gemini paid tier, and traffic above 5 GB a month at $0.15 per GB |

- **Why not $0?** Render has no free workers, and its free API sleeps after 15 minutes. The till would look offline for a minute.
- Render bills by the second, so you can stop at any time.
- Render and Supabase both go to Singapore. The region cannot be changed later.
- Supabase lets this database have 15 connections at a time in the mode we use. The API gets 5, the worker 2 and beat 1. That leaves room during a deploy, when two APIs run for a moment.
- `render.yaml` describes everything. **I create nothing that costs money before your yes.**

Sources: [Render prices](https://render.com/pricing), [Render free limits](https://render.com/docs/free), [Supabase prices](https://supabase.com/pricing), [Supabase connections](https://supabase.com/docs/guides/database/connecting-to-postgres/pooling-and-limits), [Vercel prices](https://vercel.com/pricing).

## 6. What is wrong, risky or missing

### Needs your decision (see section 7)

1. **Service charge.** When the owner switches it on, the app adds 5% to every dine-in bill by itself. The Delhi High Court upheld the rule that a restaurant may not add it automatically ([judgment, March 2025](https://delhihighcourt.nic.in/app/showFileJudgment/PMS28032025CW106832022_170351.txt)).
2. **A printed bill can still be changed under the same number.** That is a known way to steal: print, take the cash, then make the bill smaller. The GST rules you approved in `koshpos` say "cancel it and use a new number". The front end does not.
3. **Small things are missing on the screens:**
   - Cash paid out of the drawer is in the cash sum, but nobody can enter it.
   - Voiding a bill asks for the owner's PIN, but no screen sets one.
   - Reports list business bills with a GSTIN, but the Counter cannot enter a customer's GSTIN.
   - "Export for your accountant" says it was sent on WhatsApp, but no screen asks for the accountant's number.

### Outside services

4. **Razorpay test IDs may not show.** Razorpay ended typing in a UPI ID on 28 February 2026, with exceptions. Its test page still describes `success@razorpay`, but I could not confirm that Checkout still offers it. If not, we use Razorpay's test cards in the same window. I will find out first thing in phase 2.
5. **In test mode, cancelling a Razorpay payment counts as success.** So a cancelled payment can only be tested with our stand-in.
6. **Razorpay orders cannot be cancelled**, as far as I found. That is why late payments need the rule in 4.5.
7. **OpenWA works for v1, but not for real customers.** It is free (MIT licence), active and has a ready image, and I started v0.42.0 here. But it is unofficial and mostly one person's work. It had ten releases in twelve days, some of them to close security holes, and only the newest version gets fixes. WAHA and Evolution API are the other free options and carry the same risk of a blocked number, so changing brings nothing. For real customers I suggest Meta's official service, about ₹0.12 per code according to [resellers](https://www.interakt.shop/whatsapp-business-api/whatsapp-business-api-pricing/).
8. **If WhatsApp is down, owners cannot sign in.** That is acceptable for v1. Real customers need a second way, such as email.
9. **Google may read what we send to free Gemini**, and people may review it ([terms](https://aistudio.google.com/docs/terms)). Free limits are not published, so the app must cope with "too many requests". The current model is `gemini-3.8-flash`. Its paid price doubles on 1 January 2027, to $1.50 in and $7.50 out per million tokens.
10. **Vercel's free plan is for non-commercial use only** ([terms](https://vercel.com/legal/terms)). You need the $20 plan before you sell Kosh.
11. **Vercel's preview addresses may ask for a Vercel login**, so a guest's phone could not open them. We need a separate test address (question 3).

### In the front end, solved while connecting

12. **Totals and approvals trust the browser.** The server takes the amount from its own bill. A manager's approval counts for one action, by that person on that device, for 2 minutes.
13. **"Undo accept" puts back all bills**, not only that order. With several devices this would wipe other people's work. The server undoes only that order, and only before the kitchen starts.
14. **People are found by name** in captain shifts and buzz settings. The server uses the signed-in person, so two people called Rahul are no problem.
15. **Loyalty is fixed at the till**, while the owner can change it in the Back office. The server uses the owner's setting.
16. **The GST file assumes 5% and Maharashtra.** It will use the real rates and state, and add credit notes and cancelled numbers.
17. **More sample shortcuts than your list.** Waste, extra stock use, busy-day factors, a supplier who confirms by himself after 20 seconds, card charges, "often ordered with", captain hints, loyalty results and a comparison for the Baner outlet are invented. Live mode works them out, or shows nothing until there is data.
18. **Joining two bills** drops the discount and points of one. The server refuses to join bills that have payments, and says why.

### Good to know

- `main` is not protected on GitHub. I will not push to it, but a protection rule would be safer.
- The Supabase tool here can change anything in your account. That is fine with test data and must be limited before real customers.
- Law and tax points here are my reading, not advice. A CA should check bill numbers, credit notes and the GST file before the first real customer.
- I ran the 93 `shared` tests: all pass. I have **not** run the 458 browser tests yet. That is the first step of phase 1.
- Docker still holds two older data stores, `kosh_pgdata` and `kosh_seaweed-data`. I left them alone. I kept four downloaded images that phase 1 needs, about 3 GB.

## 7. My questions

| # | Question | I recommend |
|---|---|---|
| 1 | Your Supabase account has an organisation "kosh" but no project. May I create a free one called `kosh` in Singapore? | Yes |
| 2 | May I set up the $14 a month Render services at the end of phase 1? | Yes, at the end of phase 1, not now. You add the card and the keys yourself |
| 3 | May I add a second, free Vercel project as the live test address? The public address stays on sample data | Yes |
| 4 | Are the bill numbers in 4.4 right for you? | Yes, with a CA's check later |
| 5 | What happens when someone changes a printed, unpaid bill? | Keep the number and the screens. Print "Revised", keep every printed version, and show the owner who changed it and by how much. Ask the CA whether a new number is needed |
| 6 | May live bills start **without** the service charge, so the cashier adds it when the guest agrees? | Yes |
| 7 | May I add the four missing things in the existing design: "Cash paid out" in the day close, "Owner PIN" and the accountant's number in settings, and a GSTIN field for a business customer? | Yes, in phases 2 and 4 |
| 8 | May I add the three new rows to the roles table (4.2)? | Yes |
| 9 | OpenWA for v1, and Meta's official service before real customers? | Yes. You need a spare SIM only when we link it, so not yet |

If you agree with everything, "yes to all" is enough, and I start phase 1.
