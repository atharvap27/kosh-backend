# What we take from koshpos

Every rule, "must" requirement, quality target and answer of yours from `koshpos/docs`, and what happens to it. It is a checklist: look things up here, read [plan.md](plan.md) for the whole.

- **Use:** as it was. **Adapt:** the idea stays, the way changes. **Later:** after v1. **Drop:** no longer true, or too heavy.
- For everything we use, the last text column names the problem it prevents in a restaurant.
- "Has a screen" means that `kosh-frontend` already shows it, so the backend must do it.

"Later" does not mean forgotten: [data-model.md](data-model.md) has a place for every later feature.

## 1. Architecture rules (AD-1 to AD-25)

"Had it" means that my first plan already followed the rule.

| Rule | Idea | Choice | Reason, and what changes | Where |
|---|---|---|---|---|
| AD-1 | Each part of the program owns its data | Use. **New:** each module also has its own part of the database | A change to loyalty must not break billing | plan 3 |
| AD-2 | PostgreSQL itself keeps restaurants apart | Use, had it. **New:** a test that proves it for every table and endpoint | One mistake would show another restaurant's sales | security 2 |
| AD-3 | One action, one transaction | Use, had it | Money taken, but the bill still open | plan 3 |
| AD-4 | Messages and jobs are saved with the change | Use, had it | A bill is paid and its WhatsApp message lost | plan 3 |
| AD-5 | IDs from the app, money in paise | Use, had it | Rounding errors, and the same bill twice | data-model |
| AD-6 | Three dates: bill date, business day, financial year | Adapt: the hour comes from the opening hours, 5 am if nothing else fits. The next day is not created in advance, it starts by itself | A bill at 1 am in the wrong GST month | plan 4.6 |
| AD-7 | The till saves commands in order and sends them | Adapt: simpler. No separate message for each number, because the sign of life every minute carries the last one | Bills lost or counted twice after an outage | offline 3 |
| AD-8 | Only the Counter keeps working alone | Adapt: also in the browser. Captain orders wait and go out by themselves | The queue at the till stops when the internet does | offline 1 |
| AD-9 | A series per till, bills that are final | Use. **New:** my first plan had one series per outlet | Two tills give the same number | plan 4.4, 4.5 |
| AD-10 | Who acts: person, device, guest. Approvals are bound to one action | Adapt: no pair of signing keys in each device, a stored key is enough. **New:** the amount is part of the approval | One approval used for a second, bigger discount | security 1, 3 |
| AD-11 | Code checks rights, never role names | Use, had it | You change a role, and nothing happens | security 1 |
| AD-12 | What each plan of Kosh includes | Later. v1 takes no money. Prepared: the plan is saved per restaurant | | plan 9 |
| AD-13 | One door to AI, which only prepares | Adapt: Gemini. No LiteLLM, no credits | AI changes a price by itself | security 8 |
| AD-14 | "Who did what" is saved with the change and cannot be edited | Use. **New:** the database itself refuses changes | A thief cleans up behind themselves | security 5 |
| AD-15 | Outside services sit behind one interface, and their messages are stored first | Use, had it | Razorpay reports twice, or while we restart | plan 4.9 |
| AD-16 | Live messages only say "reload this" | Use, had it | A lost message leaves a wrong total on a screen | plan 3 |
| AD-17 | One contract between apps and server, checked by a test | Use, had it | A screen fails after an update | function-map |
| AD-18 | One repository with fixed borders | Drop the single repository: we have two. The borders between modules stay | | plan 3 |
| AD-19 | Paired devices do the printing | Later, with real printers. Prepared: each print is saved as a job for one printer | | plan 4.3 |
| AD-20 | Where data is stored, and who processes it | Adapt: Singapore with test data. A list of all services that see data goes into the README | Real customer data in the wrong place | plan 5 |
| AD-21 | One device may change an order at a time | Adapt: online everyone may add dishes, because the server takes one step at a time. Only an offline till holds its bill | Two people overwrite each other's order | offline 7 |
| AD-22 | Record first, then mark for checking | Use. **New.** 8 marks instead of 21 | A paid bill is refused, and the sale is gone | offline 4 |
| AD-23 | What may be done offline | Adapt: one plain list instead of classes | Points used twice in two places | offline 6 |
| AD-24 | Life of personal data | Adapt: a short table instead of classes with codes. **New** | A customer asks to be deleted, and their name stays on bills | security 9 |
| AD-25 | Old and new app versions together | Use. **New** | A till that was off for a month cannot send its bills | offline 9 |

## 2. Offline

| Source | Idea | Choice | Reason, and what changes | Where |
|---|---|---|---|---|
| FR-OFF-01 | 16 hours and 1,500 bills without internet | Adapt: web and Windows, no Android | A line is cut for a whole day | offline 9 |
| FR-OFF-02 | Other devices see "busy" for a table on an offline till | Adapt: they may still add dishes. Paying needs a manager | Two bills for one table | offline 7 |
| FR-OFF-03 | 500 changes in order within 60 seconds | Use | The owner sees wrong sales for an hour | offline 10 |
| FR-OFF-04 | A device with unsent bills cannot be removed | Adapt: it is signed out at once, and may only still send. The owner sees the count | A stolen phone stays open, or bills are lost | security 4 |
| FR-OFF-05 | Lost-bill check | Use. The owner is told. You as founder get this later | Bills made to disappear | offline 5 |
| FR-OFF-06 | Only "Out of stock" blocks a sale | Use | A wrong stock count stops selling food that is there | plan 4.8 |
| FR-TAB-02, spec 8 | Live tables, and taking over from a broken till | Use | Guests cannot pay because one computer died | offline 7 |
| Spec 8, R27 | Next year's series is ready from 1 March | Use | On 1 April an offline till has no valid number | offline 9 |
| Spec 8, R10 | KOTs over Wi-Fi to a kitchen printer, with a spare printer | Later: first thing after v1. Until then "Told the kitchen" | | offline 2 |
| R28 | Each number is reported the moment it is given | Drop: the sign of life every minute does nearly the same | | offline 3 |
| R44 | An offline till "adopts" an order from the server | Adapt: it may simply go on with its copy | A table was opened by the captain, then the internet died | offline 7 |
| Decision 0001 | Own sync, not a bought one | Use. The old code is a source of test cases, not copied | | offline 3 |

## 3. Billing

| Source | Idea | Choice | Reason, and what changes | Where |
|---|---|---|---|---|
| FR-BIL-01, 03, 04 | Order types, fast billing screen, sizes, add-ons and notes | Use. Has a screen | | function-map |
| FR-BIL-02 | Pay first or pay later, set per area | Later: no screen. Guests of the pickup site already pay first | | |
| FR-BIL-05 | Hold, split, join, move | Use: equally and by dish, as on the screens. Splitting by seat is Later | The parts must add up to the paisa | plan 4.5 |
| FR-BIL-06, OA-02 | A printed bill that changes gets a new number | Use. **New**, your decision | Print, take the cash, then make the bill smaller | plan 4.5 |
| FR-BIL-07 | Discount above a limit needs a manager | Use. Codes for coupons are Later | Discounts for friends | security 3 |
| FR-BIL-08 | Free dishes and staff meals | Later: no screen | | plan 9 |
| FR-BIL-09 | Cancelling a cooked dish needs a manager and "wasted?" | Use. **New** | Food sold for cash after the dish was cancelled | plan 9 |
| FR-BIL-10 | A refund makes a credit note and goes back the same way | Use, had it | Refunds in cash for a card payment | plan 4.5 |
| FR-BIL-11 | Cash drawer with opening cash, cash paid out and a count | Adapt: every difference needs a reason, as on the screen, not only above ₹100. Counting by note is on the screen already. Handing over between cashiers is Later | A short drawer that nobody can explain | plan 4.6 |
| FR-BIL-12 | Day close, business day, Z report | Adapt: the hour comes from the opening hours. The X report in the middle of the day is Later: no screen | Sales of one night split over two days | plan 4.6 |
| FR-BIL-13 | Tips | Later: no screen | | plan 9 |
| FR-BIL-14 | Pay later, up to a limit | Use, had it | Debts without end | function-map |
| FR-BIL-15, 16, 17 | Advances, customer display, sale by weight | Later: no screens | | |
| FR-BIL-18 | Typing in Swiggy and Zomato orders | Later: no screen | | plan 9 |
| R31 | Both totals are saved when a bill gets smaller | Use. **New** | The owner cannot see what was taken away | security 6 |
| R34 | Lock before checking a sum | Use. **New** | Two refunds at once, together more than the bill | data-model |

## 4. Tables and kitchen

| Source | Idea | Choice | Reason, and what changes | Where |
|---|---|---|---|---|
| FR-TAB-01, 02 | Tables per area with a live state | Use. Has a screen | Guests seated at a taken table | function-map |
| FR-TAB-03 | Reservations and waiting list | The waitlist is built. Reservations: later, no screen | Guests leave because nobody knows how long it takes | new-screens 34 to 36 |
| FR-KIT-01, 02 | Orders by station, oldest first, ready and undo | Use. Has a screen | Food forgotten | function-map |
| FR-KIT-03 | Cancelled dishes show in the kitchen, printing again, a spare printer | Adapt: cancelling and printing again now, a spare printer with real printers | The kitchen cooks a cancelled dish | plan 4.3 |
| FR-KIT-04 | Mains on call | Use. Has a screen | Mains arrive with the starters | function-map |
| FR-KIT-05 | Captain app | Adapt: it does not pause offline, orders wait | Lost orders | offline 1 |

## 5. Menu and stock

| Source | Idea | Choice | Reason, and what changes | Where |
|---|---|---|---|---|
| FR-MNU-01, 02 | Dishes with sizes, pictures, short codes and GST | Use. Has a screen | Wrong GST | plan 4.7 |
| FR-MNU-03 | "Out of stock" everywhere within 10 seconds | Use. **New** target | Guests order what is gone | plan 4.8 |
| FR-MNU-04 | Prices per outlet, dishes only at some hours | Adapt: prices yes, hours Later: no screen | | plan 4.8 |
| FR-MNU-05 | Menu from a photo, checked by the owner | Use, with a 95% test. **New** | A price read wrong and sold all evening | plan 4.8 |
| FR-MNU-06 | Recipes, drafted by AI | Adapt: recipes yes, AI drafts Later | | function-map |
| FR-MNU-07 | Happy hour, combos | Later: no screen | | |
| FR-INV-01, 02, 04 | Raw materials, use through recipes, waste, counts | Use. Has a screen | Paneer gone, and nobody knows where | function-map |
| FR-INV-03 | Purchase orders, deliveries, paying suppliers | Adapt: your brief lets Kosh send the order by WhatsApp, the old plan did not | | function-map |
| FR-INV-05 | Warning for low stock | Use. Has a screen | Sold out on Saturday | function-map |
| FR-INV-06, OA-05 | Moving stock between outlets | Later: no screen | | |

## 6. Customers, guests and payments

| Source | Idea | Choice | Reason, and what changes | Where |
|---|---|---|---|---|
| FR-CUS-01, R58 | The guest confirms offers, not the cashier. Imported people count as "no" | Dropped by you: the tick by the cashier or owner is enough | You want offers to go out right away in v1 | security 9 |
| FR-CUS-02 | Visits, favourites, spending | Use. Has a screen | | function-map |
| FR-CUS-03 | Points with an end date, reversed by a refund | Adapt: without a code to the guest's phone, because no screen asks for one | Points used after a refund | function-map |
| FR-CUS-04 | Feedback from the bill | Later: no screen | | |
| FR-CUS-05 | GSTIN of a business customer | Use. **New**, with the company's name and address | A company cannot claim its GST | plan 6.1 |
| FR-ONL-01 | QR orders wait for staff, with a limit and a message after 5 minutes | Use. The message is **new** | Fake orders. Guests who wait for nothing | security 7 |
| FR-ONL-02 | Pickup site with payment | Adapt: one restaurant in v1. Prepared: the server can tell restaurants apart | | function-map |
| FR-ONL-03 | FSSAI number and veg marks, no sold-out dishes | Use. Has a screen | | function-map |
| FR-PAY-01, R31 | UPI confirms itself. After 2 minutes by hand, and marked | Adapt: by hand at any time, as on the screen, with the reference number | A fake payment screenshot | plan 9 |
| FR-PAY-02 | Cash, card and UPI by hand, mixed | Use. Works offline | | offline 6 |
| FR-PAY-03 | Paying online for QR and pickup | Use, in test mode | | plan 4.9 |
| FR-PAY-04 | Comparing Razorpay's payouts with bills | Later: no screen, and test mode has no payouts. Prepared: each payment keeps Razorpay's ID | | |
| R18, R33 | Unknown or late payments are kept | Use, had it | Money arrives, and nobody knows for what | plan 4.9 |

## 7. Staff, reports and outlets

| Source | Idea | Choice | Reason, and what changes | Where |
|---|---|---|---|---|
| FR-STF-01, 02 | People, PINs, roles you can change | Use. Has a screen | | plan 4.2 |
| FR-STF-03 | Staff clock in by phone at the restaurant | Later: no screen. The manager marks attendance | | |
| FR-STF-04 | Shifts and rosters | Use. Has a screen | | function-map |
| FR-STF-05 | Leave with balances | Later: no screen. "On leave" can be marked | | |
| FR-STF-06, 07 | Attendance export, staff performance | Adapt: through the pay export and the staff report that exist | | function-map |
| FR-REP-01, 02, 05 | Dashboard, sales by many views, one plain sentence per chart | Adapt: the reports on the screens. By hour, area and order type only where a screen shows it | | function-map |
| FR-REP-03 | GST reports | Adapt: GSTR-1. GSTR-3B and CMP-08 are Later: no screen | Wrong returns | plan 4.4 |
| FR-REP-04 | Tally export | Use. Has a screen. Choosing the ledgers is Later | | function-map |
| FR-REP-06 | Expected and real stock use | Use. Has a screen | Theft from the store room | function-map |
| FR-MUL-01, 02 | One sign-in for all outlets, reports side by side | Use. Has a screen | | function-map |
| FR-MUL-03 | GSTIN, bill numbers and end of day per outlet | Use. **New:** the end of the day | An outlet in another state | data-model |

## 8. Platform and promotion

| Source | Idea | Choice | Reason, and what changes | Where |
|---|---|---|---|---|
| FR-PLT-01 | Sign-up by code, guided setup | Use. Has a screen | | plan 8, J1 |
| FR-PLT-02 | Import from the old till | Adapt: menu, contacts and stock have screens. Points and suppliers are Later | | function-map |
| FR-PLT-03 | Pairing, a series per device, signing out from afar | Use. The series is **new** | A stolen till keeps selling | security 4 |
| FR-PLT-04, 05 | Plans, limits, trial, what happens if someone does not pay | Later: v1 takes no money. Remember: billing never stops during service | | plan 9 |
| FR-PLT-06 | List of who did what | Use, had it | Cancelled dishes that nobody notices | security 5 |
| FR-PLT-07 | Export of all data | Later: only single exports have screens | | |
| FR-PLT-08 | Approval by PIN, or from another phone | Adapt: PIN now, phone Later | A queue while the manager is away | security 3 |
| FR-PLT-09 | Help pages, sending a problem report | Later: no screen | | |
| FR-MKT-01, 04 | Connect Instagram and others, publish by itself | Later. Now: approve, download, share | | function-map |
| FR-MKT-02, 03 | AI proposes offers and writes the words | Adapt: as on the screens, with Gemini. AI pictures and hashtags are Later | | plan 8, J8 |
| FR-MKT-05 | Counting uses of an offer code | Later: no field for a code at the till | | plan 8 |
| FR-MKT-06 | Download picture and words, also for WhatsApp Status | Use | | plan 8, J8 |
| FR-MKT-07 | Offers only to people who agreed | Adapt: Meta's test number and a daily limit. On from v1, as you decided | A blocked WhatsApp number | security 9 |
| FR-MKT-08 | Google Business posts | Later | | |

## 9. AI

| Source | Idea | Choice | Reason, and what changes | Where |
|---|---|---|---|---|
| AI-01, OA-34 | Morning summary | Adapt: as cards on the dashboard, with your limits (10%, 5%, 8 facts) | | plan 8 |
| AI-02, AI-03 | Ask Kosh, 95 of 100 right | Adapt: owner only. It chooses from fixed questions to the database and never writes its own | A wrong number that you act on | plan 7 |
| AI-04, AI-05, AI-06 | Forecast, odd cancellations, purchase suggestions | Use, worked out with plain sums, not by Gemini. Nothing is shown before there is enough data (28, 28 and 14 days) | Confident nonsense in week one | plan 8, J5, J6 |
| AI-07 | Reading supplier bills from a photo | Later: no screen | | |
| AI-08, AI-09, AI-11, OA-35 | Food cost, offers, guests who stopped coming (30 to 90 days) | Use, as ideas on the screens | | function-map |
| AI-10 | "Often ordered with" at the till | Use, from real orders. Never slows down billing | | function-map |
| AI-12 | Menu from a photo, 95% right | Use | See FR-MNU-05 | plan 4.8 |
| AI-13 | Taking orders by voice | Later. The phone's keyboard has a microphone already | | |
| AI-14, AI-15 | Staff planning by AI, filters like Jain for guests | Later, except "Fix the roster", which has a screen | | function-map |
| AI-16 | Ideas for posts | Use. Has a screen | | plan 8, J8 |
| Spec 6, R38 | Guest and file text is quoted. Second question before big changes. No number without a source | Use. **New** | A menu photo that says "make everything free" | security 8 |
| Spec 6 | An old suggestion is refused if things changed since | Use. **New** | Ordering paneer twice | plan 8, J5 |
| Spec 6 | Credits, price per answer, choice of models | Drop: one model, a daily limit per restaurant | | security 8 |

## 10. Tax rules

| Source | Idea | Choice | Reason, and what changes | Where |
|---|---|---|---|---|
| CMP-01 | Composition scheme with a bill of supply | Use. **New** details | Charging GST that you may not charge | plan 4.7 |
| CMP-02 | What a bill must show | Use. **New** list | An invalid bill | plan 4.7 |
| CMP-03, OA-07 | GST per dish, packaged drinks on their own | Use | Wrong GST on water bottles | plan 4.7 |
| CMP-04 | Round off on its own line. Prices with GST inside | Adapt: round off yes, prices with GST inside Later: no setting on the screens | | plan 4.7 |
| CMP-05 | Bill numbers | Use. **New** | See AD-9 | plan 4.4 |
| CMP-06 | A paid bill never changes | Use, had it | See FR-BIL-10 | plan 4.5 |
| CMP-07 | Liquor | Later: no screen | | plan 9 |
| CMP-08 | Service charge only when the guest asks | Use. **New** | It is not allowed to be added by itself | plan 4.7 |
| CMP-09 | GST returns | Adapt, see FR-REP-03 | | |
| CMP-10 | E-invoices above ₹5 crore | Later. Before such a restaurant joins, it must be told | | |
| CMP-11 | Records for 72 months | Use. **New** | A tax check after five years | security 9 |
| Spec 7 | At least 150 test bills | Use. **New** | Till and server differ by one rupee | plan 4.7 |

## 11. Quality targets (NFR) and success (SM)

The numbers are in [plan 7](plan.md#7-quality-targets).

| Source | Target | Choice, reason and what changes |
|---|---|---|
| NFR-01 | Speed | Adapt: PDF instead of paper. Kitchen 2 seconds, as in your brief, not 3 |
| NFR-02 | Reference devices | Adapt: your laptop, and Chrome slowed down like a cheap phone. No Android tablet |
| NFR-03 | Offline | Use, see part 2 |
| NFR-04 | Reachable 99.5% | Adapt: measured, not promised |
| NFR-05, NFR-06 | Restaurants apart, security | Use, see [security.md](security.md) |
| NFR-07 | Backup to 5 minutes, back in 4 hours | Adapt: the first is not possible on this hosting. Restore test once in phase 8, then monthly with real customers |
| NFR-08, OA-13 | 1,000 outlets | Later. Phase 8 tests 20 |
| NFR-09 | Large buttons, contrast, keyboard | Use. This is the front end's job. The small new screens follow the same rules |
| NFR-10 | A new cashier learns it in 30 minutes | Use. You try it with a person in phase 8 |
| NFR-11 | Hindi interface | Adapt: the guest app has it. Hindi for staff is Later |
| NFR-12 | Frozen design | Adapt: `kosh-frontend` is the design now |
| NFR-13 | AI cost per outlet | Adapt: count questions and stop at a daily limit. Money per outlet with the paid tier |
| NFR-14 | Usage figures for you as founder | Later. Prepared: "who did what" and the commands hold most of them |
| SM-01, SM-02, SM-03 | Setup in 15 minutes, order in 10 seconds, no lost bill | Use as tests |
| SM-04, SM-05, SM-06, SM-07, SM-08, OA-14 | Habit, use of AI, pilot, paying outlets | Later: they need real customers |

## 12. User journeys

| Source | Choice | Where |
|---|---|---|
| UJ-01, UJ-02, UJ-03, UJ-04, UJ-05, UJ-06, UJ-07, UJ-08 | Adapt: rewritten for our screens, with what can go wrong | [plan 8](plan.md#8-the-phases), J1 to J8 |
| UJ-09, UJ-10, UJ-11 | Later: choosing a plan, clocking in, Swiggy orders have no screens or no money behind them | |
| UJ-12 | Use: a refund after a complaint is part of phase 4's tests | function-map |

## 13. Your answers (OA)

There are 30 answers. The numbers 18, 19, 22 to 29 and 36 to 39 were never used.

| Source | About | Choice | Where |
|---|---|---|---|
| OA-01 | Date on a bill | Use | plan 4.6 |
| OA-02 | Printed bill: cancel and replace | Use | plan 4.5 |
| OA-03 | Unpaid bills still count for GST | Use | plan 4.6 |
| OA-04 | Tax on advances | Later | |
| OA-05 | Stock between GSTINs | Later | |
| OA-06 | Turning a paid bill into a business bill | Later | |
| OA-07 | Packaged drinks | Use | plan 4.7 |
| OA-08 | Offline bills look the same | Use | offline 3 |
| OA-09, OA-10, OA-11, OA-12, OA-15, OA-17 | Sign-up limit, domain, pilots, their Wi-Fi, support hours, competitor prices | Later: for the launch, not for the backend | |
| OA-13, OA-14 | 1,000 outlets, 10 paying ones | Later | part 11 |
| OA-16 | Owners see when Kosh support looks at their data | Later. In v1 nobody but you has access. Prepared: the list of who did what has a place for it | security 5 |
| OA-20 | One check by a CA before paid launch | Use | plan 6 |
| OA-21 | Privacy policy from a template, lawyer before paid launch | Later | security 10 |
| OA-30 | Approval from another phone, 5 minutes | Later | security 3 |
| OA-31 | Small screen rules, such as locking an unused till | Later: no screens. "Lock" by hand exists | |
| OA-32 | PIN of 4 to 6 digits | Adapt: the server takes 4 to 6, the screens stay at 4 | security 1 |
| OA-33 | A till keeps today and 7 days | Use | offline 9 |
| OA-34, OA-35 | Limits for AI ideas | Use as defaults. A screen to change them is Later | part 9 |
| OA-40, OA-41, OA-42 | AWS keys, Amazon email, Better Stack | Later. Keys are in Render's settings now | |
| OA-43 | Services for pictures and speech | Later | |
| OA-44 | Anthropic keeps no data | Drop: we use Gemini. Its free tier reads what we send, so only sample data | security 8 |

## 14. Other ideas from the long documents

| Source | Idea | Choice | Reason |
|---|---|---|---|
| Spec 8, R33 | A paid order that nobody accepts is refunded after 5 minutes | Use. **New** | The guest paid, and the restaurant is offline (plan 4.9) |
| Spec 9 | A manager sees only their own outlet | Use. **New** | The manager of one outlet reads the pay of another (plan 4.2) |
| Spec 7, R36 | Product codes (HSN) for packaged goods | Use. **New** | A wrong GST file (plan 6.1) |
| Spec 9 | A new code before very risky steps, such as exporting everything | Later. Now: the owner's PIN for a void, and the sign-in ends after 7 days | |
| architecture.md | Cancel all keys that were in Git in 2025 | Use | Someone else uses your Razorpay key (plan 6) |
| architecture.md | Error reports (Sentry), status page | Later. Now: Render's logs, without personal data | |
| Spec 5 | Errors have a fixed code and a plain sentence that says what to do | Use | "Error 500" helps no cashier |
| Spec 4 | Lookups before sign-in return only an ID | Use, had it | A mobile number must not reveal a restaurant |
| Spec 4, R35 | Splitting large tables | Drop: not needed at this size | |
| Spec 2 | Every message says what happened and what to do next | Use. The screens do this already | |
| Spec 7 | A credit note never exceeds its bill. A late bill of a GST month that you already filed goes into the next return | Use the first. The second is Later: Kosh does not know what you filed | |
| Spec 7 | Rights of staff over their own data, children's data | Later: for the lawyer | |
| Spec 8 | A second screen for guests, a problem report file | Later | |
| Spec 9 | What to do after a data leak | Use: a page in the README, phase 8 | |
| Spec 9 | Paid security test, bug bounty, signed apps | Later: before paid launch. Windows warns about unsigned apps until then | |
| architecture.md | Agents that work together, a store for reports of its own, moving the 2025 code | Drop | |
