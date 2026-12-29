# Kosh backend: the plan (phase 0)

Written 25 December 2026, improved on 26 December with your ideas from `koshpos`. Your answers of 26 December are worked in, and you said yes to phase 1. Prices and limits were read on 25 December and may change.

| File | What is in it |
|---|---|
| This one | What we build, in which order, what it costs, and my questions |
| [new-screens.md](new-screens.md) | **A picture of everything I add to your screens** |
| [offline.md](offline.md) | What each app does without a connection |
| [security.md](security.md) | Who can do what, dangers, customer data |
| [from-koshpos.md](from-koshpos.md) | Every idea from `koshpos`: used, changed, later or dropped |
| [data-model.md](data-model.md), [function-map.md](function-map.md) | Every table, and every function with its endpoint. For the builder |

**Short of time?** Look at [new-screens.md](new-screens.md), then read the decisions in section 9.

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
| `getNextBillNumber()` and `bill.number` | the number 2412 | the text "A2412" (section 4.4) |
| `recordPayment` | no UPI reference | the reference, or the card's last 4 digits and approval code |
| `cancelSentDish` | only a reason | also the approval, and whether the food was wasted |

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
| Shape | One program with 18 modules, each with its own part of the database. A module uses another only through its public functions; a test enforces this | Easy to run and change |
| Rules | Bill sums, GST, day close and stock sums are plain functions without database code | They can be tested alone |
| Bill sums | One file of cases, checked by both the TypeScript and the Python version | They stay equal to the paisa |
| Writes | Each write is a command with its own ID, made by the app. The server remembers the ID and its answer. From phase 2 on, a till also counts its commands | A double tap or retry gets the first answer again. Offline work in phase 7 sends the same commands later, so nothing is built twice |
| Two people, one table | The server locks the bill, then applies "add this dish", never "replace the whole bill" | No dish is lost |
| Things that already happened | Accepted and marked for checking, never refused ([offline.md](offline.md), section 4) | A paid bill cannot be undone by a rule |
| Restaurants apart | Two walls and a test that proves them ([security.md](security.md), section 2) | One mistake must not show another restaurant's sales |
| Live updates | WebSocket, not server-sent events | A browser allows only 6 open server-sent streams per address. On the laptop all apps share one address, so a few tabs would block each other |
| "Online" | Means the server answered in the last 10 seconds | True on a laptop without internet too |
| Four apps, one address | Each app has its own sign-in cookie, and each request says which app it comes from | Otherwise signing in to one app would mix with another |
| Windows apps | The screens ask the program, and the program asks the server. It keeps the key of the device in Windows' own store, where no script of the screens can read it | Cookies do not work well there |
| Jobs | Saved in the database first, then handed to Redis. Beat looks for forgotten ones every few seconds | An empty Redis loses nothing |
| Files and prints | The server makes PDF and Excel files | Files made in the browser lose Hindi and the ₹ sign today |
| Offline (phase 7) | The Counter saves first and sends afterwards, on the web and in Windows ([offline.md](offline.md)). The bill rules it needs are already in the front end | One solution for both |
| Changes to the database | Only through Alembic. A new column comes first, the old one goes later | A till with last month's version keeps working |

**Measured on your laptop.** I ran PostgreSQL 17, Redis, OpenWA (baileys, no number linked), a worker, beat and the API in throwaway containers. At rest they used about **700 MB** of the 1.9 GB that Docker has. No change is needed, and without OpenWA it is less. I will measure again under load in phases 1 and 2.

## 4. My proposals for the open points

### 4.1 QR codes that a real phone can open

A setting, `KOSH_PUBLIC_URL`, holds the address for QR codes. If it is empty, the Back office address is used, as today. `start-kosh.cmd` shows the laptop's Wi-Fi address (such as `http://192.168.1.5:5171`) and offers to use it. The phone also needs a Windows firewall opening for port 5171. I will show you the exact rule and ask first.

### 4.2 Managers in the Back office

- **Giving access:** on a person's page under Staff, the owner sees a switch, "Can open the Back office" ([picture 19](new-screens.md#19-can-open-the-back-office)). It needs a mobile number that nobody else signs in with.
- **Signing in:** the same screen and code as the owner.
- **Taking it back:** ends that person's sign-in at once, on every device.
- **Seeing who did what:** a list of changes, for owners only, as a new tab under Staff ([picture 20](new-screens.md#20-who-did-what)).
- Built in live and sample mode, with tests in both.

**Roles and rights are two things.** Manager, Cashier, Captain and Chef are roles, and a restaurant may add its own. Each line of the roles table is a right that you tick for a role. The three new lines are rights, because today no line decides who may open Stock, Roster or Customers. You said yes to them ([picture 18](new-screens.md#18-three-new-lines-in-the-roles-table)). How the database keeps them: [data-model.md](data-model.md), section 5.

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

I prefer new lines to hidden rules, because you can see and change them.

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

This is your decision (OA-02). 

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
| Sales of a day | Go by the business day. It decides one thing: does a sale at 1 am count for last night or for the new day? |
| When the business day ends | Set per outlet, because restaurants close at different times. Kosh fills it in from the opening hours: 5 am, or 2 hours after closing if you close later than 3 am. If the opening hours change, it follows, unless you chose a time yourself. You can always change it ([picture 6](new-screens.md#6-business-day-ends-at)) |
| 1 April | Numbers start again at 1 at midnight, even though the business day is still 31 March. A bill that is not printed yet gets a number of the new year |
| Closing the day | Every printed, unpaid bill is paid, put on account or marked "unpaid". "Unpaid" needs a reason and a manager's PIN. GST counts for all of them (OA-03). Tables that are still eating move to the next day with a manager's PIN, as today |
| Cash | Each till counts its own drawer. The last till to finish closes the day. A difference needs a reason, as today |
| A till that is offline or not counted | The last till can still close the day with a manager's PIN. The report names what is missing |
| Bills that arrive after closing | They keep their day and are added under the day report as "came later". A closed day never opens again, and its printed numbers never change |
| Nobody closed the day | At that hour a new day starts by itself. The old one waits to be counted |

### 4.7 What a bill shows, and its sums

- **On every bill:** legal name and trade name, address, GSTIN, FSSAI number, "Tax invoice", number, date and time, place of supply, dishes with quantity and price, the service code (996331) or the code of the packaged goods (HSN), GST per rate split into CGST and SGST, round off, total, and how it was paid. For a business customer also their name, address and GSTIN.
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
- **Nobody accepts a paid pickup order,** for example because the restaurant is offline: after 5 minutes the money goes back by itself, and the guest sees the refund page that exists today, with a new reason. If the order came while the restaurant was closed, the counter has until 10 minutes after opening.

## 5. Hosting and monthly cost

You decided: **everything free for now**, also if it is slow.

| Part | Now: $0 | For paying customers, US dollars a month |
|---|---|---|
| API on Render | Free. Sleeps after 15 quiet minutes, wakes in about a minute | $25 (2 GB, 1 CPU) |
| Worker and beat | **Inside the API**, because Render has no free workers | $14 |
| Redis | Free (25 MB, forgets at a restart, which does no harm here) | $10 (256 MB, saved to disk) |
| WhatsApp | Meta's test number ([6.3](#63-outside-services)) | About ₹0.12 per code or bill, about ₹0.86 per offer |
| Supabase | Free (500 MB, pauses after a quiet week, no backups) | $25 (8 GB, daily backups kept 7 days) |
| Vercel | Free | $20 for one person |
| **Total** | **$0** | **about $94, and WhatsApp messages** |

**What free means for you**

- **The first person in the morning waits about a minute.** While a till is open, it says "still here" every 5 minutes, which keeps the server awake. The apps say "Kosh is starting", not "No internet".
- **While the server sleeps, nothing happens by itself.** When it wakes, it first does what is overdue, such as a late message or ending yesterday.
- **The API, worker and clock fit into 512 MB.** I measured it on the laptop, in a container with the limits of Render's free server (512 MB, a tenth of a processor): 115 to 225 MB in use. It answers 26 to 28 seconds after it wakes up, and Render adds its own time to that. If the worker is still starting, the API sends a sign-in code itself.
- **750 free hours a month** are enough for one server that is always on, not for two.
- **No backups.** So I add a command that saves a full copy to your laptop, and a test that restores it. Please run it daily once anything real is in there.
- **A pilot with a real restaurant** still has two limits that are rules, not speed. Google may read what goes to free Gemini, so AI must stay off or be paid. And Vercel's free plan is not for commercial use.

Everything runs in Singapore: it is Render's nearest place, and the database should be next to the API. From your laptop, one way there and back takes about 50 ms (measured on 26 December 2026). `render.yaml` describes it all. **I create nothing that costs money.**

Sources: [Render prices](https://render.com/pricing), [Render free limits](https://render.com/docs/free), [Supabase prices](https://supabase.com/pricing), [Supabase connections](https://supabase.com/docs/guides/database/connecting-to-postgres/pooling-and-limits), [Vercel prices](https://vercel.com/pricing).

## 6. What is wrong, risky or missing

### 6.1 Missing on the screens

You said yes to all five fields. How they look: [new-screens.md](new-screens.md), pictures 1 to 5.

1. Cash paid out of the drawer is in the cash sum, but nobody can enter it.
2. Voiding a bill asks for the owner's PIN, but no screen sets one.
3. Reports list business bills with a GSTIN, but the Counter cannot enter a customer's GSTIN.
4. "Export for your accountant" says it was sent on WhatsApp, but no screen asks for the accountant's number.
5. Packaged drinks need their own product code (HSN) on the bill and in the GST file. The dish page has no field for it, and the file calls everything "restaurant service".

### 6.2 Wrong on the screens

6. Two texts promise that the kitchen gets orders without internet. It does not ([offline.md](offline.md), section 2).
7. The web Counter cannot be opened again without internet today. Phase 7 adds this.
8. The approval window always asks for the first manager in the list. If that person is off, nobody can approve. Now you choose who agrees.
9. The day close says "no more bills can be added to today". Bills from an offline till can.

### 6.3 Outside services

10. **Razorpay test IDs may not show.** Razorpay ended typing in a UPI ID on 28 February 2026, with exceptions. Its test page still describes `success@razorpay`, but I could not confirm that Checkout still offers it. If not, we use Razorpay's test cards in the same window. Found out on 26 December 2026: the window has no field for a UPI ID, only a QR code. Netbanking is the easy way to test. It leads to a demo bank with the buttons "Success" and "Failure", and both work with Kosh.
11. **In test mode, cancelling a Razorpay payment counts as success.** So a cancelled payment can only be tested with our stand-in.
12. **Razorpay orders cannot be cancelled**, as far as I found. That is why late payments need the rule in 4.9.
13. **WhatsApp goes through Meta's official service**, as you decided. OpenWA is out.
    - **Free now:** when we set it up, Meta gives us a test number by itself ([Meta](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-phone-numbers/phone-numbers)). You need no SIM. It can write to about 5 phones that you add and confirm ([guide](https://richautomate.in/blog/whatsapp-cloud-api-test-number-sandbox-india-2026)).
    - **Not certain:** Meta's pages do not say if a test number may send our own texts, such as a sign-in code. I test that first. If not, codes appear in the server log, as in your brief, and only while there is sample data.
    - **Offers go out in v1** as soon as the owner presses Send, as you decided. Meta must approve the text of an offer first. So v1 reaches only the phones that you added, and only if the test number may send our own texts. If it may not, the screen says that the message was only saved.
    - **Later:** a real number must be able to get a call or SMS and must not be in use on WhatsApp. So a landline of the restaurant may do.
    - **Price:** resellers name about ₹0.12 per code or bill and ₹0.86 per offer, plus GST ([list](https://productgrowth.in/tools/engagement/whatsapp-business-platform/)). Meta changes its prices for India on 1 January 2027 ([Meta](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing)).
14. **If WhatsApp is down, owners cannot sign in.** That is acceptable for v1. Real customers need a second way, such as email.
15. **Google may read what we send to free Gemini**, and people may review it ([terms](https://aistudio.google.com/docs/terms)). Google does not publish the free limits. Measured on 28 December 2026: `gemini-3.8-flash` allows only 20 requests a day, which is 10 questions for all restaurants together, and it was too busy to answer all that day. So Kosh uses the lighter `gemini-3.5-flash-lite`. It answers in about 2 seconds, allows 500 requests a day, which is 250 questions for all restaurants together, and later costs $0.30 in and $2.50 out per million tokens, instead of $1.50 and $7.50. `KOSH_GEMINI_MODEL` changes the model.
16. **Vercel's free plan is for non-commercial use only** ([terms](https://vercel.com/legal/terms)). You need the $20 plan before you sell Kosh.
17. **Vercel's preview addresses may ask for a Vercel login**, so a guest's phone could not open them. So we use a separate test address, as you agreed.

### 6.4 In the front end, solved while connecting

18. **Totals and approvals trust the browser.** The server takes the amount from its own bill and checks each approval itself ([security.md](security.md), section 3).
19. **"Undo accept" puts back all bills**, not only that order. With several devices this would wipe other people's work. The server undoes only that order, and only before the kitchen starts.
20. **People are found by name** in captain shifts and buzz settings. The server uses the signed-in person, so two people called Rahul are no problem.
21. **Loyalty is fixed at the till**, while the owner can change it in the Back office. The server uses the owner's setting.
22. **The GST file assumes 5% and Maharashtra.** It will use the real rates and state, and add credit notes and cancelled numbers.
23. **More sample shortcuts than your list.** Waste, extra stock use, busy-day factors, a supplier who confirms by himself after 20 seconds, card charges, "often ordered with", captain hints, loyalty results and a comparison for the Baner outlet are invented. Live mode works them out, or shows nothing until there is data.
24. **Joining two bills** drops the discount and points of one. The server refuses to join bills that have payments, and says why.
25. **Two tills would both print** a bill that a captain or guest asks for. The server gives the print to one of them.

### 6.5 Good to know

- **Old keys:** your architecture document says that keys of the 2025 version once got into Git (database, OpenAI, SendGrid, Razorpay). If you have not cancelled them, please do. Never use them for Kosh again.
- `main` is not protected on GitHub. I will not push to it, but a protection rule would be safer.
- The Supabase tool here can change anything in your account. That is fine with test data and must be limited before real customers.
- Law and tax points here are my reading, not advice. A CA checks once before paid launch, as you decided. My list for them: a series per till, numbers that are not strictly in the order of dates when a table sits past midnight, GST on the service charge, "No GST" dishes on a normal bill, and refunds after 30 November for the year before.
- In phase 1 I ran all tests of the front end before I changed anything: 93 `shared` and 458 browser tests passed.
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
| Counter opens | 5 s | Phase 2, and offline in phase 7 | Yes on the laptop. Online up to a minute if the server was asleep |
| Guest menu opens on 4G | 3 s | Slowed-down browser, phase 3 | Yes, with small photos, while the server is awake |
| Billing without internet | 16 hours, 1,500 bills | Phase 7. A small trial already in phase 2 | Yes |
| 500 waiting changes sent | 60 s | Phase 7. Also a full day, about 10,000 changes, while billing goes on | I expect so for the 500. A full day may take 20 minutes, and nobody has to wait for it |
| Bills lost in outages | 0 | Every test of phase 7 | Yes, except a till that is destroyed while offline |
| From sign-up to the first bill | 15 minutes | Phase 4 by typing, phase 6 by photo | Yes |
| Ask Kosh answers right | 95 of 100 questions | Phase 6, 30 of them in Hinglish | I measure it. The free Gemini limit may stretch the test over several days |
| Server reachable | 99.5% a month | A check from outside, from phase 8 | **Cannot be promised.** The free server sleeps after 15 quiet minutes, and the free database after a quiet week. From phase 7, tills bill anyway |
| Data lost if the database breaks | 5 minutes at most | Restore test in phase 1, again in phase 8 | **No.** Free has no backup, so everything since your last copy to the laptop is lost. From phase 7 the tills bring back the bills of 8 days. Paid: a day for $25, a few minutes for about $100 more |
| Back after a broken database | 4 hours | The same test | Yes, once there are backups |
| 1,000 outlets | 5 bills a minute each | Phase 8 tests 20 outlets | **Not proven.** The design allows it. This hosting plan does not |

**Measured in phase 2,** on the laptop, with the real apps against a real server:

| Target | Allowed | Measured |
|---|---|---|
| Counter opens | 5 s | 0.3 s |
| Add a dish | 0.1 s | 0.05 s |
| Search a dish | 0.15 s | under 0.01 s |
| Bill saved as PDF | 2 s | 0.5 s |
| Order shows in the kitchen | 2 s | 0.5 s |
| Three dishes ordered and sent | 10 s | 0.8 s, typed by a script |

**Measured in phase 3,** in the same way, with the laptop slowed down to the speed of an ordinary Android phone. The middle one of five openings counts:

| Target | Allowed | Measured |
|---|---|---|
| Guest menu opens on 4G | 3 s | 2.3 s |
| The same on a weak 4G connection | no target | about 3 s |

This is without the time that a sleeping server needs to wake up, and with drawn pictures instead of photos.

**Measured in phase 4,** in the same way, but with the laptop on battery, which makes it clearly slower: the version of phase 3 needed 3.0 s for the guest menu on the same day. So compare these numbers with the limit, not with the tables above.

| Target | Allowed | Measured |
|---|---|---|
| Counter opens | 5 s | 0.6 to 1.0 s |
| Add a dish | 0.1 s | 0.07 to 0.09 s |
| Bill saved as PDF | 2 s | 0.8 to 0.9 s |
| Order shows in the kitchen | 2 s | 0.8 to 0.9 s |
| Guest menu with 15 photos opens on 4G | 3 s | 2.5 s |
| The same on a weak 4G connection | no target | about 3 s |
| From sign-up to the first bill, by typing | 15 minutes | Works, and a test does it from start to end. **How long a person needs is not measured** |

Lists load a small copy of each photo, which the server makes when the photo is added.

**Measured in phase 5,** with the laptop on battery, on two days. Everything is within its limit except two values that change from one measurement to the next. **"Add a dish"** took 0.10 to 0.14 s on the first day and 0.05 s on the second (0.1 s is allowed). **The guest menu on 4G** opened in 2.6 s on the first day and in 3.0 to 3.4 s on the second (3 s are allowed), with exactly the same guest app. Both have to be measured again with the charger plugged in.

**Measured in phase 6,** with the laptop on battery:

| Target | Allowed | Measured |
|---|---|---|
| Counter opens | 5 s | 0.4 s |
| Add a dish | 0.1 s | 0.099 s, very close to the limit |
| Bill saved as PDF | 2 s | 0.4 s |
| Order shows in the kitchen | 2 s | 0.8 s |
| Guest menu with 15 photos opens on 4G | 3 s | 2.9 s, but two of five openings took longer: 3.1 and 3.5 s |
| Menu dishes and prices read right | 95% | 98.6% (136 of 138) on our 16 sample menus. Before one better instruction for tilted photos it was 95.0%. Menus of real restaurants are not measured, because they would go to Google |
| Ask Kosh answers right | 95 of 100 | 99 of 100 had the right facts. 93 of 100 were also in the language of the question. The causes are fixed, but **the last test with the fixes is still open**, because the free limit of the day was used up. The numbers behind the 100 questions are right, checked against separate database queries |

Google's package adds 23 MB to the worker, which leaves room on the laptop and on Render.

**The trial with 1,500 bills: yes, a browser can keep them.** Each bill was saved in about 3 ms, all 1,500 needed 6 MB, and all were there after the browser was closed and opened again. The browser did not promise to keep the data when the disk is full, so Kosh asks for it at every start since phase 7. A real power cut was not tried.

**Measured in phase 7,** with the charger plugged in:

| Target | Allowed | Measured |
|---|---|---|
| Counter opens | 5 s | 0.3 s |
| Add a dish | 0.1 s | 0.01 to 0.05 s. The till no longer waits for the server |
| Bill saved as PDF | 2 s | 0.2 s |
| Order shows in the kitchen | 2 s | 0.5 s |
| 500 changes arrive after an outage | 60 s | 22 s |
| 1,500 bills made without internet | none is lost or counted twice | All arrived once, also after the browser was closed and opened in between. A dish took 0.015 s, and 0.005 s while they were sent. This was one quick run, not a real day of 16 hours |
| Guest menu with 15 photos opens on 4G | 3 s | **Not reached: 3.0 to 3.3 s** |
| The same on a weak 4G connection | no target | about 4.1 s |

**Why the guest menu is too slow.** Phase 7 did not cause it: the guest app from before phase 7 took just as long. Loading needs under 1 s. The rest is the work of a slow phone, about 1 s to start the app and 1 s to draw the menu. Loading the letters earlier saves 0.2 s on 4G but costs 0.45 s on a weak connection, so it stays as it is. The next thing to try, in phase 8, is to ask the server for the menu while the app is still starting. That should save about 0.3 s on every connection. Until then, this one test fails.

A last one needs people, not tests: a new cashier takes 10 orders alone after 30 minutes of explanation. Please try this with someone in phase 8.

**Measured in phase 8,** with the charger plugged in:

| Target | Allowed | Measured |
|---|---|---|
| Counter opens | 5 s | 0.3 s |
| Add a dish | 0.1 s | 0.01 s |
| Search the menu | 0.15 s | under 0.01 s |
| Bill saved as PDF | 2 s | 0.15 s |
| Order shows in the kitchen | 2 s | 0.5 s |
| An order with three dishes | 10 s | 0.5 s |
| 300 bills made without internet are sent (1,051 changes) | no target | 34 s |
| Guest menu with 15 photos opens on 4G | 3 s | 2.3 to 3.0 s in the middle of five openings. A single one took up to 3.1 s, so this is only just within the target |
| The same on a weak 4G connection | no target | about 3.6 s |
| Backup of the sample data | no target | 1.6 s, 4.4 MB |
| Everything deleted and restored from the backup | 4 hours | 2.7 s. All 192,830 rows in 112 tables were the same as before. A second restore into the full database was refused |
| Power cut of the whole server while a till bills | nothing is lost | Nothing was lost, and everyone was still signed in |
| Cleaning of old data | nobody waits | 0.6 to 0.8 s an hour, in small portions |
| A guest's order shows on every captain's phone, measured later on battery | 2 s | 0.24 s |
| An order that a captain accepts shows in the kitchen, measured later on battery | 2 s | 0.27 s |

**How many outlets one server holds.** Each outlet had a till, a captain's phone and a kitchen screen, and made 5 bills a minute. "Slow" means that 5 of 100 answers took longer.

| Server | Outlets | Middle answer | Slow |
|---|---|---|---|
| Laptop, one processor core | 20 | 0.09 s | 0.25 s |
| As small as Render's free server (a tenth of a core) | 1 | 0.5 s | 1.4 s |
| The same | 3 | 2.2 s | 6.6 s |

So the **free server is enough for a pilot with one busy outlet**. A Counter does not wait for it, because it saves by itself, but kitchen screens and guests do. Before several busy outlets start, take a bigger server: Render's next size costs $7 a month and has five times the power. One full core holds about 20 outlets. 1,000 outlets are not proven: they need many servers.

## 8. The phases

The order stays. The size changes in two places: phase 2 grows a little, and phase 7 clearly.

| Phase | What | New since the first plan | Journeys at the end | Size |
|---|---|---|---|---|
| 1 | Foundation, sign-in, first online version | Isolation test, rights as data, list of who did what, removing devices, copy to the laptop and restore test, travel time to Singapore, Meta's test number, does it all fit into 512 MB | none yet | Large |
| 2 (approved, online) | Counter, kitchen, floor, payments, day close | A series per till, cancel and replace, approvals per action, "Needs checking" list, commands counted per till. Trial: can a browser keep 1,500 bills? | J2, J4 | Largest |
| 3 (approved, merged) | Guest | Limits on orders, message after 5 minutes | J7 | Medium |
| 4 (approved, merged) | Back office for the daily work | The list of who did what as a page, late bills in the day report. One more test: a refund after a complaint | J1 by typing, J6 by hand | Large |
| 5 (approved, merged) | The rest of the Back office | none | J5 without AI | Large |
| 6 (approved, online) | AI | 95% tests, limits, quoted text | J1 by photo, J5, J6 and J8 with AI | Medium |
| 7 (approved, online) | Offline and Windows, in two steps: **7a** web Counter, captain and kitchen, **7b** Windows apps | Catching up, missing bills, taking over a table, old versions | J3 | Large, was medium |
| 8 (built, waits for your yes) | Final check | Restore test, load test, cleaning old data, all journeys again. A content policy for the web apps, as the Windows apps have. The guest menu within 3 s on 4G. Updates of the Windows apps | all | Medium |

**Since phase 7** the Counter, the captains and the kitchen go on without a connection. Sample mode stays as it is.

**The journeys.** Each one is an automatic test, and also a list for you to try by hand.

| | What happens | What can go wrong, and must be handled |
|---|---|---|
| J1 | An owner signs up with a code, photographs the menu, checks prices and GST, pairs a till and prints a first bill | The code does not come. The photo cannot be read, so they type the dishes or use Excel. No printer, so a PDF |
| J2 | A table of six. The captain seats them and sends orders, the kitchen marks them ready, the guests ask for the bill, the cashier splits it three ways: two pay by UPI, one in cash | Two people add dishes at once. A UPI payment is not confirmed, so it is marked by hand with its reference. A dish is added after printing, so the bill is replaced. The three parts must add up to the paisa |
| J3 | The internet stops at 8 pm. The Counter goes on billing and tells the kitchen by voice. At 9:30 pm it comes back, everything arrives once, and the kitchen cooks nothing twice | The browser is closed in between. The captain's phone held an order. Two tills changed one table. One bill is missing |
| J4 | At 1:30 am the drawer is ₹180 short. The cashier gives a reason, a manager closes the day, and the report reaches the owner | A table is still eating. A printed bill is unpaid. The second till is offline, and its bills come the next morning |
| J5 | Kosh says that paneer will run out by Saturday. The owner opens the purchase order, changes it and approves it. The supplier gets it on WhatsApp | Too little data for a forecast. The stock changed since the suggestion. WhatsApp is down |
| J6 | Kosh notices three dishes that one cashier cancelled after cooking. The owner opens the list of who did what and sees who approved each | A false alarm. The approval was given offline |
| J7 | A guest scans the code at table 9 and orders. The cashier or any captain accepts, and the kitchen gets it | Nobody accepts for 5 minutes. A dish ran out meanwhile. The guest left and orders from home. The guest loses the connection while sending |
| J8 | Kosh suggests a Tuesday lunch offer. The owner changes the words, approves, and downloads the poster to share | The dish is out of stock on Tuesday. The offer has ended. Kosh must never say "posted" |

**The list of BACKEND-PROMPT.md, section 13,** and the test for each point. "Live" is `shared/e2e-live` in `kosh-frontend`, with real browsers against a real server.

| Point | Test |
|---|---|
| 1. A new owner up to the first bill | Live `owner` |
| 2. A captain's order until it is paid | Live `evening` |
| 3. An order with a table's QR code | Live `guest` |
| 4. A prepaid order that is refused, with the refund once | Live `guest`, and `e2e-razorpay` with Razorpay's own window |
| 5. A split bill, to the paisa | Live `evening` and `counter` |
| 6. A day with ₹10,000 that closes without a difference | Live `days` |
| 7. A new price everywhere, and paid bills stay | Live `office` |
| 8. A dish that is out of stock everywhere | Live `counter` |
| 9. Two tills and a captain at once | Live `busy` |
| 10. The server stops during billing | Live `offline` and `many` |
| 11. A debt that is paid the next day | Live `days` |
| 12. A removed till, and a role without a right | Live `till`, `owner` and `offline`, and `test_walls` |
| 13. Ask Kosh gives the number of the report | `test_assistant`, and live `assistant` |
| 14. Restaurant A cannot reach B | `test_walls`, and live `till` |
| 15. The whole server restarts | Live `restart` |
| 16. A manager in the Back office | Live `office` |

**What these new tests found in phase 8,** all repaired:

- With two busy tills, a tap could take many seconds. Every answer of the server was saved once for each part of the screen, up to hundreds of times.
- Sales in the first second after "Open a new day" still counted for the closed day.
- An owner who paired many devices could reach the limit for wrong codes, although all codes were right.
- The first version of the cleaning took the dishes off old bills in the Back office.
- A Windows app that was opened again right after a crash or "End task" could vanish without a word, because Windows still held its files. Now it waits until they are free, usually for less than a second.

Left out, because no screen exists: free staff meals (J6), and counting how often an offer code was used (J8).

## 9. Decisions

**Decided by you on 26 December 2026**

| Topic | Decision |
|---|---|
| Supabase | A free project `kosh` in Singapore |
| Render | Free, slow is fine |
| Vercel | A second free project as the live test address |
| Bill numbers | One series per till, "Bill A2412" (4.4) |
| Paid by hand | UPI needs the 12-digit reference. Card needs the last 4 digits and the approval code |
| Cancelling a cooked dish | A manager's PIN and "Was the food wasted?" |
| Day close | Each printed, unpaid bill is paid, put on account or marked "unpaid" |
| After v1 | Free dishes and staff meals, tips, Swiggy and Zomato, liquor. The database has a place for them ([data-model.md](data-model.md), section 4) |
| Plan prices | Later |
| Language | English is always on the bill. The switch only adds Hindi, and is off by default |
| Kitchen without internet | "Told the kitchen", two texts corrected, printer after v1 |
| WhatsApp | Meta's official service, no OpenWA |
| Database | Designed for the whole product from the start, in modules ([data-model.md](data-model.md)) |
| Data and backups | Whatever is free: Singapore, and a copy to your laptop |
| Business day | A field "Business day ends at". Kosh fills it in from the opening hours, the owner can change it (4.6) |
| Missing fields | Five new ones: cash paid out, owner's PIN, company bill, accountant's number, product code (6.1) |
| Small screen parts | All six: choice of manager, taking over a table, the missing-bill question, late bills in the day report, the unsent count when removing a device, and what a guest sees if nobody answers |
| Offers on WhatsApp | The tick by the cashier or owner is enough. The guest confirms nothing extra. Offers go out right away in v1, only to customers with the tick, with a daily limit |

**The last three questions, all answered on 26 December 2026**

| # | Question | I recommend | Final decision |
|---|---|---|---|
| 13 | May the roles table get three more lines: stock, roster, customers (4.2)? They are things a role may do, not new roles | Yes | Yes |
| 20 | Do the pictures in [new-screens.md](new-screens.md) look right to you? I name six choices at the top that I made while drawing | | Yes |
| 19 | May I start phase 1? | | Yes |
