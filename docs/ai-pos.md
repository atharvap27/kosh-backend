# Kosh is an AI POS

What was built after the owner watched the demo on 31 December 2026. **The base rule: Kosh is not only a POS, it is an AI POS.** It looks at the figures of each restaurant, thinks, suggests, measures what came of it, and learns. Nothing is a template.

The sections have the numbers of the owner's points. The database changes are all in migration `0012`.

## The rules for all AI

- **Our server supplies every number.** Gemini chooses from a fixed set of look-ups, and the server runs them for this restaurant only. An answer with a number that no look-up returned is not shown.
- **Nothing happens before the owner says yes.** This holds for offers, prices, recipes, photos, messages and posts.
- **Names, mobile numbers, salaries and PINs never go to an AI.** A guest is "guest 1". Our server puts the name in afterwards.
- **What guests and files say is data, never an instruction.**
- **If the AI fails, only that part waits.** Billing never needs it.
- The screen says so when a stand-in made something: "These are sample pictures", "Nothing was put on Instagram".

## 1. Real payments

- Each restaurant connects its own Razorpay account under Settings, Payments. Kosh never holds the money.
- `KOSH_LIVE_PAYMENTS=true` lets a restaurant connect live keys (`rzp_live_`) while the server is still for trying out. Without it, Kosh refuses them. The keys of the server itself must stay test keys.
- `examples/live-test-menu.csv` is a menu with dishes for ₹1, ₹2, ₹3, ₹5 and ₹10. Load it into a restaurant of its own, under Menu, "Import a menu".
- Razorpay looks at the website before it gives live keys. So the start page links to the terms, privacy, refunds and contact pages. They are in `kosh-frontend/start`, and `contact.json` there holds the company's name and address.

## 4. One address for all restaurants

`https://kosh-live.vercel.app` asks "Where do you work?".

| Who | Opens | How Kosh knows the restaurant |
|---|---|---|
| Owner, manager | Back office | Mobile number and code |
| Cashier | Till | The till is connected once with a code from the Back office. After that it shows this restaurant's people, and each uses a PIN |
| Captain, kitchen | Captain or kitchen | The phone scans a code from the Back office once. After that, a PIN |
| Guest at a table | The QR code on the table | The code belongs to one table |
| Guest who picks up | `/guest/#/r/coconut-leaf-fort-kochi` | Every outlet has a page of its own. The owner copies the link under Settings, Outlet |

## 6. Customers who pay later

Customers, "Pay later" lists who owes how much and since when, the oldest first. "Received" writes down cash, UPI or card. "Remind" opens WhatsApp with the words ready.

## 7 and 8. PINs and names

People change their own PIN on the till or phone. Owners change theirs under Staff, and can give anyone a new one there. The setup asks for "Restaurant name" and "Outlet".

## 9. Photos of dishes

- Menu, Photos shows every dish without a photo. The owner adds their own, or Kosh makes one.
- 50 photos a month for each restaurant (`KOSH_PICTURES_A_MONTH`), posters included. Gemini describes the dish and Cloudflare Workers AI paints it.
- The owner sees each photo and says yes. A photo that does not look like the dish misleads guests, and the screen says so.

## 10. Recipes

- After a menu was read, Kosh writes what goes into one plate of each dish, 20 dishes at a time, in g, ml or pieces.
- It uses items that the stock has already, and learns from recipes that the owner has checked.
- A recipe counts only after the owner accepted it. From then on, each sale takes its items from the stock.

## 11. Paying at the table

A guest who asks for the bill pays on their own phone, through Razorpay or by UPI. The captain can show the same QR code on their phone. The Counter still can, too.

## 13. Guests

- Customers lists visits, usual bill, spending, last visit and points, and sorts by each of them.
- **Someone is missing** if they stay away much longer than their own rhythm. A guest who came every week is missing earlier than one who came every month.
- "Invite back" writes a message for each missing guest, from what they usually order, when they came, and what went wrong last time. At most 10 at once, with at most 20% off, for 21 days.
- Only guests who agreed to messages get one. The owner can change the words, sends or refuses each one, and later sees who came back.

## 14. Managers agree wherever they are

"Ask manager" on the till sends the question to every manager's phone and to the Back office. The first answer counts. A question ends after 10 minutes. The PIN on the till still works, for example without internet.

## 15, 19 and 20. The agent

Code: `kosh/assistant/agent`.

1. **It gathers** 28 days of sales, dishes, dishes bought together, times in the kitchen and at paying, stock, staff, ratings with their words, and all its lessons.
2. **It looks closer.** Twice it may ask for up to 4 more look-ups to explain something odd.
3. **It suggests** up to 4 ideas, each with what it saw and how to see whether it worked: a note for the kitchen, a new dish or set with a price, another price, a change to a dish, a post, less to buy, one more captain, or something for the owner to do.
4. **Our code checks** every number, dish and price. For example, a price may change by 30% at most.
5. **The owner says yes, changes it, or says no and why.**
6. **It measures** the 28 days before the yes beside the days after it, from 14 days on. 10% is a change. Less may be chance.
7. **It learns.** "Did not work" becomes a lesson for this restaurant. Kosh reads all lessons before it suggests again. The owner can read them, remove a wrong one, and add their own.

The dashboard starts with what Kosh noticed, once a day, above the figures.

It uses the better model `KOSH_GEMINI_THINKER`. On the free key that is 20 questions a day for all restaurants together. After that the smaller model answers.

## 16 and 17. Posts and Instagram

- Promote, "Create a post" is a talk. Kosh looks at the figures, offers up to 3 ways with a reason, and makes the words, colours, typeface and picture after the owner chose one. "Make it shorter" or "without the price" changes it.
- The owner connects an Instagram business or creator account under Settings, Apps. After the yes, Kosh posts the poster there and shows the link.
- Kosh never sees the Instagram password. The key that it gets is stored encrypted and renewed by itself.

## 21 and 22. Money that Kosh does not move

- The bank account of an employee is only written down, so that the owner has it when paying. The full number is encrypted.
- If the Counter refuses an order that is already paid, Kosh asks Razorpay for the refund by itself. The guest reads "Refund started" until Razorpay confirms it.

## What is kept, and for how long

See [security](security.md#9-customer-data). New: talks about posts 30 days, messages to guests 12 months, notes and questions to managers 24 months.
