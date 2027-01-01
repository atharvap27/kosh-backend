# Working offline

What happens when an app cannot reach the Kosh server. Built in phase 7. The plan is in [plan.md](plan.md). You agreed to the new buttons and texts. How they look: [new-screens.md](new-screens.md), pictures 8 to 13.

**"Offline" means that the server did not answer for 10 seconds.** On your laptop the server is in the same room, so a lost internet line stops only WhatsApp, Razorpay and Gemini. Online, the server is far away, so a lost internet line cuts off every app at once. The rest of this file is about that case.

## 1. Who does what

| App | Still works | Blocked | The screen says | When the connection is back |
|---|---|---|---|---|
| **Counter, web** | New bills, tables, dishes, discounts, printing, cash, card, UPI by hand, pay later, counting cash. Also after closing and opening the browser | See section 6. New orders do not reach the kitchen (section 2). The waitlist | "No internet. Keep billing." and "Offline, 2 waiting to sync" (as today) | Everything goes out by itself, in order. "Back online. All 12 items synced." |
| **Counter, Windows** | The same. Its data is safer (section 8) | The same | The same | The same |
| **Captain** | Seeing tables, taking orders, asking for the bill, marking a payment | New orders reach nobody yet. Live table changes. The waitlist | "No internet. 1 order waiting. It goes to the kitchen when you are back online. Tell the kitchen if it is urgent." (as today) | Orders go out by themselves if the app is open. Old ones arrive marked "Sent late" (section 2) |
| **Kitchen screen** | Seeing the tickets it has, marking dishes ready | New tickets | "Not connected to the counter since 8:42 pm. These tickets are safe, but new ones will not appear." (as today) | New tickets appear. Dishes marked ready are sent |
| **Back office** | Looking at what is already open | Every change | "You are offline. These numbers are from 8:42 pm. You can look around, but changes need the internet." (as today) | Numbers reload |
| **Guest** | Reading the menu that is already open | Ordering, calling a waiter, asking for the bill, paying | "You are offline. You can read the menu. Connect to order, or call Ravi over." (as today) | Ordering works again. A guest on mobile data can still order while the restaurant is offline, but no till sees it. After 5 minutes the guest reads that nobody has answered yet, and to ask a waiter |

## 2. New orders to the kitchen: the weak point

**Plainly: while the internet is down, a new order does not reach the kitchen screen.** The Counter, the captain and the kitchen talk only through the server. There is no kitchen printer yet. Someone must tell the kitchen.

Two texts on the screens are wrong today. The Counter says that new KOTs still reach the kitchen over Wi-Fi. The kitchen screen says to ask for paper KOTs. Both would make staff wait for food that nobody is cooking.

| Option | What it means | Cost and effort | My view |
|---|---|---|---|
| **A. Tell the kitchen, and Kosh remembers it** | The till lists every order that the kitchen does not have, in large letters. Someone reads it out or shows it, then taps "Told the kitchen" | Small, no cost | **Build in v1** |
| **B. A second internet line** | A phone hotspot or a router with a SIM card. Then nothing stops at all | No work for me. You pay for the SIM | **Recommend it to every restaurant** |
| **C. A kitchen printer** | The Windows app sends KOTs to a printer on the Wi-Fi, without the internet | A printer and some work | **First thing after v1.** The KOT is already saved as a print job, so it fits later |
| **D. The till serves the other apps over Wi-Fi** | The Windows till passes orders on to the kitchen and the captains | Large. Browsers do not let a secure web page talk to a computer on the Wi-Fi without extra set-up | Later, if C is not enough |

**No dish may be cooked twice.** So after an outage:

- An order that someone marked "Told the kitchen" arrives as information: "Told at 8:42 pm". It does not ring.
- Any other order older than 10 minutes, also from a captain, arrives marked "Sent late, ask before cooking".

## 3. How saving and sending works

1. **Save first.** The till saves the change and what it prints in one step, then prints, then sends. A crash or a power cut between two steps loses nothing.
2. **One line of changes per till.** Each change has its own ID and the next number in that till's line. The server takes them in order and each one once.
3. **Same code, online and offline.** The server runs the same function for a change that comes at once and for one that comes three hours later.
4. **A finished bill is complete.** It carries its own dishes, prices, GST, discount and total, so it never depends on another message.
5. **Trying again:** after 1, 2, 4 seconds and so on up to 32, then once a minute. Up to 200 changes go in one message.
6. **A sign of life every minute.** The till says how many changes wait, its last change number and its last bill number. The server answers with the time and the last change it has.
7. **If the server has fewer changes than the till sent, the till sends them again.** This also repairs the server after a backup is restored: the bills of up to 8 days come back by themselves.

## 4. Never refuse what already happened

A guest has paid and left. Refusing that bill later would lose a sale and its GST. So the server **accepts everything a till did offline**, and marks it for checking if a rule was broken.

| Mark | When | What the owner does |
|---|---|---|
| Missing bill | A till used a number, and no bill came (section 5) | Answers one question |
| Different sum | The server's total is not the printed one. The printed one counts | Tells support: this is a mistake in Kosh |
| Not allowed | The person had lost the right, was removed, or went over a limit | Looks at it |
| Paid twice | Two devices took money for the same bill | Refunds one |
| Changed in two places | See section 7 | Looks at it, joins the bills if needed |
| Late | The bill came after its day was closed | Nothing. It is listed under the day report as "came later" |
| Wrong clock | The till's clock was more than 10 minutes wrong | Sets the clock |
| Device removed | Work came from a device after it was removed, or a till with waiting work never came back | Looks at it |

**Where the owner sees it:** as a line under "Needs you" on the dashboard, and as a note on the bill in Sales.

A message that the server cannot read at all is put aside and kept. The rest of the line goes on.

## 5. Lost bills

Once a till is online and nothing waits, the server compares the bill numbers that the till used with the bills that arrived. Every number must be open, paid, unpaid, cancelled or given back. If one is missing, the owner hears about it within 5 minutes and chooses:

- **Found:** it has arrived in the meantime.
- **It was printed:** they enter the total, date and GST rate from the paper, so the GST file is right.
- **It was never printed:** the number is listed as cancelled.

**What this cannot do:** if a till is destroyed while offline, the server never hears about bills made after its last sign of life. It can only tell the owner that this till had gone offline and never came back.

## 6. What needs the internet

Each of these stays visible and says "This needs the internet."

- Confirming a UPI payment by itself. The QR code still works, with the restaurant's own UPI ID. The cashier checks the guest's phone and types the reference
- Using loyalty points, and looking up a customer whom this till has not seen in the last 8 days
- Taking money for old dues
- Refunds and voids (Back office only)
- Closing the day and opening a new one. Counting the cash works offline
- Accepting table and pickup orders
- Pairing a device, and changing menu, prices, people or rights

A bill on WhatsApp waits and goes out later. "Out of stock" works for this till at once, and for the others later.

**Pay later** works for a customer whose dues the till knows. If the limit turns out to be broken, the bill is marked.

## 7. Two devices, one table

**Online,** the server changes a bill one step at a time: "add this dish", never "replace the bill". So nothing is lost.

**Offline,** a bill belongs to the till that worked on it last. On other devices it shows "On Till 1, offline since 8:12 pm", once the server has heard nothing for 3 minutes. Others may still add dishes. To print it or take the money, a manager's PIN takes it over. This is also how a second till continues after the first one breaks.

If both changed the bill anyway:

| What happened | Result |
|---|---|
| Both added dishes | All dishes stay |
| Both cancelled the same dish | It counts once |
| One till closed the bill, someone else added dishes | The paid bill stays as it is. The new dishes go on a new bill for that table, marked |
| Both printed it | Each paper has its own number, because a till prints only its own numbers offline. The paid one counts and the other is cancelled, marked |
| Both took money | Both payments stay, marked "paid twice" |
| Both seated guests at the same free table | Two bills on one table. A person joins them. Kosh never does it alone |

## 8. The browser is weaker than the Windows app

| | Browser | Windows app |
|---|---|---|
| Unsent bills | Lost if someone clears the browser's data, or if the computer runs out of space. Kosh asks the browser to protect them, but it may say no | Not touched when someone clears a browser. Lost only if the app's data is deleted or the disk breaks |
| Opening without internet | Works after the first visit | Always works |
| Key of the device | In a protected cookie. Someone who controls the browser can still use it | In Windows' own key store |
| Checking a PIN offline | A person with time and skill at that computer could work out a 4-digit PIN | Harder, but not impossible |

**What we do about it**

- We recommend the Windows app for the main till, and the web for a second one.
- A web till shows a warning while bills wait: "Do not clear this browser. 12 bills are not sent yet."
- After its data is cleared, a till must be paired again and gets a new letter for its bill numbers. So a number can never be used twice.
- Every approval by PIN that was given offline is shown as such in the list of who did what.
- A device keeps PIN checks only for people who may use it. They work only on that device.

## 9. Limits

| Limit | Rule |
|---|---|
| How long | No end. We test 16 hours and 1,500 bills. After 24 hours: "Offline for 1 day. Bills are safe on this device. Connect soon so the owner can see them." |
| What a till keeps | The open business day and the 7 days before it (OA-33). Unsent work is never deleted |
| Personal data on a till | Names and numbers only on those bills. Not the whole customer list |
| 1 April | The till changes the year in its bill numbers and starts again at 1, by itself. It needs no connection |
| Wrong clock | The till corrects its clock by the last server time it knows. A difference above 10 minutes is marked |
| Old version | The server understands changes from app versions of the last 90 days. An app updates only when the till is locked and nothing waits, never during billing |
| Removing a device | It is signed out at once. It may only still send what is waiting, and then its data is deleted ([security.md](security.md), section 4) |

## 10. How we prove it

Automatic tests. In the front end: `e2e-live/offline`, `version` and `many`, and `e2e-windows` for the real Windows apps. On the server: `test_offline.py` and `test_old_apps.py`.

- Stop the server after each single step of billing, start it again: every bill is there once.
- Kill the app between saving, printing and sending.
- Lose the server's answer, so the till sends the same change twice.
- 500 waiting changes arrive in order within 60 seconds.
- 1,500 bills over 16 hours, with a restart in between. Then all of it goes out while billing goes on.
- Two tills and a captain change the same table offline: every row of section 7.
- Offline from 30 March to 2 April.
- Clock one hour wrong. An app version from last month. A device that was removed.
- Restore an old backup: the tills fill the gap.

**Old versions:** before each new version goes online, a full run of the live tests with `KOSH_RECORD=till-YEAR-MONTH.json` saves one example of each kind of change into `tests/data`. The server has to understand all these files. A file may go 90 days after the next version.

**Not proven:** a real power cut of a till, a full disk, and 16 real hours. The 1,500 bills were made one after the other. A power cut of the server was tried in phase 8 (`e2e-live/restart`): everything on it was killed at once, a till billed on, and nothing was lost.
