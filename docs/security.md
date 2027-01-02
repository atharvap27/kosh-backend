# Security and privacy

Who can do what, what could go wrong, and how customer data is handled. The plan is in [plan.md](plan.md).

## 1. Who can act

| Who | Signs in with | Can reach |
|---|---|---|
| Owner | A code by WhatsApp to their mobile number | Everything of their own restaurant |
| Manager in the Back office | The same, only after the owner allows it | Their own outlet, and there what the roles table gives them ([plan 4.2](plan.md#42-managers-in-the-back-office)) |
| Person with a PIN | A PIN of 4 to 6 digits on a paired device (the screens use 4) | What their role allows, at that outlet |
| Paired device | A key that it got once from a pairing code | Names of staff and settings, nothing else until someone signs in |
| Guest at a table | The code in the QR | The menu, and their own visit to that table |
| Guest who picks up | A key on their own phone | Their own orders |
| Razorpay | A signature on each message | Only payment news |

**The server checks a right, never a role name** ([data-model.md](data-model.md), section 5). So when you change the roles table, the server follows at once. The screens hide things only to be helpful.

**The server decides who did something** from the sign-in, never from a name that the app sends.

**What stops a stranger with a table's code:**

- The code opens a visit. It ends 30 minutes after the bill is paid, 4 hours after the last order, or at once when you make new codes. After that the phone sees nothing of the table. The visit belongs to the browser window, so someone who opens the page again at home has to scan the code again.
- Nothing goes to the kitchen until the counter or a captain accepts it. "Who did what" shows who accepted or rejected.
- A captain's phone gets orders from tables only. Pickup orders, with the customer's name and number, stay at the Counter.
- At most 4 orders of a table and 3 of a pickup guest wait for an answer at the same time. Each table can send 20 orders and 20 waiter calls in 10 minutes, and 20 wrong codes from one address lock it out for 10 minutes.
- The phone never says that it paid. The server checks Razorpay's signature, then asks Razorpay itself.

## 2. Two walls between restaurants

1. Every query asks only for rows of the signed-in restaurant.
2. PostgreSQL itself refuses rows of any other restaurant, even if a query forgets to ask.

**The proof, in every test run:**

- A test lists all tables and fails if one with restaurant data has no wall.
- A test signs in as restaurant A and tries every endpoint with the IDs of restaurant B. Each must answer "not found".
- A test runs queries without any filter. They must return nothing.

## 3. Approvals

- An approval counts **once, for one action**: this discount on this bill, or this dish cancelled. If the discount is typed again, or another bill is meant, it does not count.
- It ends after 2 minutes. It saves who asked, who agreed, the amount and the device.
- The cashier chooses who agrees: a manager or the owner. That person types their PIN on the same device. Approving from another phone comes later (OA-30).
- An approval that a till checked offline is saved, and shows "offline" beside the name under "Who did what".

## 4. Removing a device

"Remove" signs the device out at once: nobody can bill or see anything on it. If it still holds unsent bills, it may do one last thing, which is to send them. Then its data is deleted.

So a lost phone is shut out immediately, and no bill disappears. Work that it did after it was removed is marked. The dialog says how many items were waiting. Today it says that they are lost.

## 5. Who did what

A list that the app can only add to. The database refuses to change or delete a line. It holds the person, the approver, the device, the time, the amount, and the value before and after.

It covers: cancelled dishes, discounts above the limit, printed bills that were cancelled or replaced, refunds and voids, printing again, prices, roles and PINs, Back office access, cash paid out, a day closed with open questions, devices, deleted customers, exports, and every AI suggestion that was approved. The owner reads it in the Back office. A customer appears only as a number, never by name.

**Changed while building phase 4:**

- An owner has a PIN too. It is needed to void a bill, and works at the till like a manager's PIN. Five wrong tries lock it for 5 minutes. A manager with the right to void uses their own PIN.
- A manager's sign-in checks the access at every request. When the owner takes it back, the next tap signs that person out, and their open page closes within seconds.
- Photos of dishes are open to anyone who has their address, because guests see them without signing in. The address is a long random ID. Contact files are never kept as files: their rows wait in the database until they are added or cancelled.

**Changed while building phase 5:**

- Pay is only sent to the owner and to people with the right "See pay". Everyone else gets an empty value, not a hidden one.
- An approved month is locked: its attendance, overtime, advances and payslips no longer change.
- Photos of suppliers' bills are private: the server checks the sign-in and the right "Manage stock and buying" each time. Photos for posters are open to anyone who has their address, like photos of dishes, because they are made for guests.
- Offers go only to people with the tick, checked again when they go out, and to at most 250 people a day.

**Changed while building phase 7:**

- A till keeps the open day and the 7 days before it in its own database, with the names and numbers on those bills. Everything else about customers stays on the server.
- Each device gets its own form of the PINs, only of people who may use it. It checks a PIN with it when there is no connection, and proves to the server afterwards that the PIN was right. The PIN itself is never saved or sent later.
- A change that the server could not do is kept for support without keys, proofs, mobile numbers and card details.
- The Windows apps show only their own screens. Their web part may talk only to Kosh. The key of the device is in the Windows Credential Manager, for that Windows user.
- `KOSH_ADDRESS` can point a Windows app only to this same computer, for trying things out. Every other address is ignored.

## 6. How staff could steal, and what stops or shows it

| Trick | What stops it | What shows it |
|---|---|---|
| Print a bill, take the cash, then make the bill smaller | A lower total needs a manager. A yes for a dish that comes off counts for its price only. The old number stays, cancelled | Both totals are saved |
| Take cash, then say "paid by UPI" or "by card" | The 12-digit UPI reference, or the card's last 4 digits and approval code | Every payment marked by hand is listed for the day, to compare with the bank |
| Cancel a dish after it was cooked and keep the money | A manager's PIN | Cancelled dishes per person |
| Give a friend a discount | A manager above the limit | Discounts per person |
| Take money without a bill | Nothing can fully stop this | Kitchen orders without a paid bill, and stock that does not match sales |
| Go offline, then delete the app to hide bills | The till tells its last bill number every minute | "Missing bill" and "till never came back" |
| Use someone else's PIN | 5 wrong tries lock that name for 5 minutes | The list shows person and device |
| Change the clock to move a sale to another day | The server's time counts | "Wrong clock" |
| Count the cash wrong on purpose | Expected cash is worked out by the server | The difference, with the reason, goes to the owner |

## 7. Other dangers

| Danger | Protection |
|---|---|
| Guessing sign-in codes | 3 tries, 10 minutes, then a new code. Asking for codes never locks out the real owner |
| Someone makes us send many codes | 3 codes in 15 minutes and 10 a day per number, 20 an hour per internet address, Indian numbers only |
| Guessing pairing or table codes | Pairing code: once, 10 minutes, 10 wrong tries an hour. Table codes are long and random |
| Someone pretends to come from many addresses, to get around these limits | The server believes only the address that Vercel names, and Vercel proves itself with a secret |
| Fake orders from a photo of a QR code | Staff must accept each one. 10 orders in 10 minutes per visit |
| A fake "paid" message | The signature is checked, each message counts once, and the server asks Razorpay itself |
| Stolen owner sign-in | Ends after 7 days without use and after 30 days in any case. Signing out ends it on the server. The list shows new devices |
| A bad link or website acts as the signed-in owner | Cookies that other sites cannot use, and a check of where each request comes from |
| Text on a screen that runs as code | All text is shown as plain text, and a strict content policy |
| A dangerous file | Size and type checks. Files are read, never run |
| A key in Git or in a log | A check before each push. Logs hide keys, codes, PINs and mobile numbers |
| Too many requests | 3,000 a minute per internet address, because all devices of a restaurant share one. Ten devices need about 1,600 on an evening with ten bills a minute (load test, `evaluations/load.py`). A till that catches up after an outage stays far below it, because it sends up to 200 changes in one request |

These limits were checked with a load test in phase 8.

**The check of phase 8** (December 2026):

| What | Result |
|---|---|
| Known holes in the packages | Web apps: none. Windows apps: none, but three packages for Linux are no longer looked after, and Windows does not use them. Server: one, in Pillow (CVE-2026-137940), without a repaired version. It is about a function that Kosh does not use, for a file type that Kosh does not open |
| Keys in Git | None, in the whole history of both repositories |
| What strangers see online | Only the apps and `/api`. The list of endpoints and all other files answer "not found" |
| Content policy | The browser runs only our own code and talks only to Kosh. The Guest app may also open Razorpay's payment window. A test opens every app and fails if something else is allowed (`e2e-live/policy`) |
| Functions in the database | Each looks only where it should, so nobody can put another function in between |
| Pairing codes | Only wrong ones count towards the limit. Before, an owner who paired many devices could lock themselves out |

This was my own check. A second person has to do one before real customers (section 10).

**New versions of the Windows apps** come by themselves from the public releases of `kosh-backend` on GitHub, as soon as you publish the first one. An app installs only a file that is signed with the key on the owner's laptop, and only a newer version than its own. It waits until nobody works and nothing waits to be sent. `shared/windows/try-update.mjs` in `kosh-frontend` tests this with a real installation, also with a file that someone changed.

**Keys and bank accounts that restaurants enter:**

- The secret of a Razorpay account and the bank accounts of the staff are encrypted before they reach the database (AES-256, with a key made from `KOSH_SECRET_KEY`). Each one can only be opened for the restaurant and person it belongs to, so a copied row is worthless somewhere else. If you change `KOSH_SECRET_KEY`, they cannot be read any more and have to be entered again.
- The secret never comes back to a browser. The Back office shows only the Key ID.
- Kosh asks Razorpay whether the keys work before it saves them, at most 10 times an hour.
- Live keys are refused while `KOSH_SAMPLE_DATA_ONLY` is on. The test keys in the server's settings work only for the sample restaurant. All others use their own.
- Only the owner can read or change where a salary goes. "Who did what" says that it changed, never the numbers.
- To show the name of a bank, the server asks `ifsc.razorpay.com` for the branch. It sends only the IFSC code.

## 8. AI

- Dish names, notes, guest messages, files and photos go to Gemini marked as **data, never as instructions**. Even if a text fooled it, Gemini has no tool that can change, send or pay anything. It can only read, or prepare something for you to approve.
- Never sent: customer names, mobile numbers, staff pay and PINs. People appear as "Customer 1".
- An answer with a number that no query returned is not shown.
- A suggested discount above 30%, or a purchase above ₹25,000, asks you a second time.
- 30 questions in 10 minutes, and a daily limit per restaurant.
- Your key is on Google's free tier, so only sample data goes to it.

**Built in phase 6:**

- Names in a question become "[customer-1]" before they leave the server, and turn back into names in the answer. Mobile numbers are taken out. Pay of a single person is never answered: Kosh points to the page Pay.
- 30 questions in 10 minutes and 200 a day for each restaurant. Every question to Gemini is in a cost log, and at $5 a month (at the paid price) the AI stops for that restaurant. Nothing else stops.
- Ideas and Ask Kosh are for the owner only. A manager gets a refusal from the server, not only a hidden page.
- A price that is not clear on a menu stays empty, and the owner has to type it.
- **What guests write in a rating** goes to Gemini as data, without names and mobile numbers. Our own code finds the numbers and the steps. An answer with another number, a link or a missing step is thrown away, and the page shows our own words.
- A second question comes before a price cut of more than 30% and an order above ₹25,000.

**Added with [the AI round of 31 December 2026](ai-pos.md):**

- **Cloudflare** gets only the description of a dish or a poster, to paint it. It gets no names, figures or files.
- **Instagram** gets a poster and its words, and only after the owner's yes. The key of the account is encrypted, renewed by itself, and gone as soon as the owner disconnects. Kosh never sees the password.
- **Missing guests** are "guest 1" for the AI, with their dishes, visits and usual bill. Our server puts the first name in afterwards. A message goes only to guests who agreed.

## 9. Customer data

India's privacy law (DPDP) makes the restaurant responsible and Kosh its helper. This is my reading. A lawyer should check it before the first real customer.

- **Two separate purposes:** bills and loyalty, and offers. Yes to one is not yes to the other. Each yes is saved with who, when and how. Offers check it again at the moment of sending.
- **Ratings are public, whatever the stars,** and the phone says so before the guest sends one. The page shows stars, reasons, words and the day. It never shows the table, the bill, the time or a mobile number, and the first name only if the guest ticked the box. The owner can hide words with insults or private details. Guests read why, the stars stay, and "Who did what" keeps who hid it.
- **Who gives the yes to offers:** the cashier or owner sets the tick, as you decided. The guest confirms nothing extra. So the restaurant must really ask, and must be able to show it later.
- **Offers go out in v1** when the owner presses Send, with a daily limit. If a guest no longer wants offers, someone removes the tick, and the next offer leaves them out.
- **People from an imported list** count as "not agreed", unless the owner says that they agreed. The owner's word is enough, and it is saved with name and time.
- **Deleting a customer** removes the name, number, notes, points, birthday and messages. Bills stay, without the name, because tax law needs them. Someone who still owes money cannot be deleted, and the screen says why.
- **Ratings** hold no name. The page takes the first name from the customer list, so it goes when the customer does. If a customer is deleted, the words of their ratings go too, and only the stars stay.
- **Less is safer:** tills keep names only for 8 days. The kitchen never sees mobile numbers. Reports and logs have none.

**How long we keep things**

| Kind | How long |
|---|---|
| Bills, payments, credit notes, day reports, who did what, proof of consent | 72 months from the date the year's GST return is due |
| Orders without a bill, that a group waited for a table, kitchen tickets and notes, stock movements, attendance, ratings, questions to managers, ideas and what Kosh learned from them, customers who no longer come | 24 months after the last use |
| Where the salary of someone who left goes | 90 days |
| Messages that were sent, and what Kosh wrote to guests who stayed away | 12 months |
| Imported files, Ask Kosh questions, talks about posts, photos from Kosh that nobody used, technical records, and who was on the waitlist | 30 days |
| Sign-in codes | 1 day |
| Menu, tables, settings | Until 90 days after a restaurant leaves |

**How it works.** The worker cleans once an hour, in small portions, so that nobody at a till waits (`core.forget`, newest in `migrations/sql/0014_forgetting.sql`, and `kosh/counter/forgetting.py`). The app itself still cannot delete any of these records.

- **The dishes on a bill stay with the bill.** The Back office shows an old bill from them, and the tax office may ask for it. Notes about a dish go after 24 months, unless they are printed on the bill.
- **What a supplier sent stays with his bill**, because it is part of the accounts. Payslips and money given in advance stay too.
- **A customer who owes money is never removed.** The others are removed after 24 months without a visit, exactly as if the owner had done it, and the activity list shows it.
- **A till's last number stays**, because the till counts on from it.
- **Bills and payments:** nothing deletes them yet. The first ones may go in January 2034 (a bill from the year that ends in March 2027, a return due on 31 December 2027, and 72 months).
- **A restaurant that leaves:** v1 has no button for it. Until there is one, this is done by hand, together with the owner.
- There is no line about links to a bill any more, because v1 has none: an e-bill is a text.

## 10. Before real customers

These are fine for sample data, but not later:

- Where real data is stored. Your plan in `koshpos` said India. For now it is Singapore, because that is free and near. Ask the lawyer before real customers.
- A daily backup is not enough for everyone ([plan 7](plan.md#7-quality-targets)).
- A second way to sign in if WhatsApp fails.
- The keys of the 2025 version must be cancelled, if that has not happened ([plan 6](plan.md#6-what-is-wrong-risky-or-missing)).
- Gemini's paid tier, a real WhatsApp number with Meta, and a second person's security check.
- **The key for Windows updates** (`.kosh` in the owner's user folder) needs a safe copy outside the laptop. Who has it can put a program on every till. Without it, no installed app can ever be updated again.
- If data ever leaks: tell the restaurants within 24 hours, and the Data Protection Board in detail within 72 hours. The steps are in [data-leak.md](data-leak.md), also the report to CERT-In within 6 hours.
