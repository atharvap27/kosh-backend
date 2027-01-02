# New parts on the screens

Everything that I add to your finished screens, one picture each. The plan is in [plan.md](plan.md).

- **The purple dashed frame shows what is new.** It is only in these pictures, not in the app.
- These are your real apps with sample data. I drew the new parts into them for the picture. Nothing is built, and `kosh-frontend` is unchanged.
- "Till 2", names and amounts are examples.

| Pictures | Why | Your answer |
|---|---|---|
| 1 to 5 | Five missing fields (question 12) | Yes |
| 6 | When the business day ends (question 7) | Yes |
| 7 to 12 | Six small parts (question 15) | Yes |
| 13 to 17 | They follow from your answers 5, 6, 8 and 14 | Yes |
| 18 | Three new lines in the roles table (question 13) | Yes |
| 19 and 20 | Managers in the Back office, as your brief asks | Yes |
| 21 to 23 | Found while building phase 5 | Yes, built in phase 5 |
| 24 | Captains answer guests' orders, and help at every table | Yes, built on 29 December 2026 |
| 25 to 27 | Tips, stars and feedback, designs for the table codes, the page with every rating | Yes, built on 29 December 2026, without the Google button in 26a |
| 28 to 32 | The simple version of payments, Google and salaries | Yes, built on 31 December 2026 |
| 33 | A dish on the bill that was never served | Yes, built on 2 January 2027 |
| 34 to 36 | The waitlist, and seats at each table | Yes, built on 2 January 2027 |

**Offers on WhatsApp need no new part.** The tick for "agreed to offers" and the Send button exist already.

**Six choices that I made while drawing.** You said yes to all of them:

1. **Company address (picture 4).** I added a field for it, because GST law asks for it on a bill to a registered company ([Rule 46](https://taxinformation.cbic.gov.in/content/html/tax_repository/gst/rules/cgst_rules/active/chapter6/rule46_v1.00.html)).
2. **The owner's PIN also works at the till (pictures 2 and 7).** So the owner can agree when no manager is there.
3. **The date of a missing bill (picture 9).** The question also asks for it, because it decides the GST month.
4. **Refund "within 24 hours" (picture 12).** This promise is on your screen today. As far as I know, a normal Razorpay refund takes 5 to 7 working days. I checked it: that is right. With your yes the screen now says "usually within 5 to 7 working days".
5. **A bill marked "unpaid" needs a manager's PIN (picture 17).** Otherwise someone could keep the cash and say that the guest ran away.
6. **"Who did what" is a new tab under Staff (picture 20).** Only the owner sees it.

## The five missing fields

### 1. Cash paid out of the drawer

**Where:** Counter, Day close, Count cash. **When:** someone took cash for vegetables, gas or an advance. The line "Paid out" exists today, but nobody can enter it.

![A new button "Add cash paid out" under the expected cash](screens/01a-cash-paid-out-button.png)

![The window: amount, what for, note](screens/01b-cash-paid-out-window.png)

### 2 and 3. Owner's PIN, and the accountant's WhatsApp

**Where:** Back office, Settings, Payments. **When:** you set both once. Voiding a bill asks for the owner's PIN. "Export for your accountant" sends the file to that number.

![Two new fields below the existing ones](screens/02-owner-pin-and-accountant.png)

### 4. Bill for a company

**Where:** Counter, the Customer window (F5). **When:** a guest wants the bill in the name of their company. The three fields open only after the tick.

![A tick "Bill for a company" with GSTIN, name and address](screens/04-bill-for-a-company.png)

### 5. Product code (HSN)

**Where:** Back office, Menu, a dish. **When:** only for packed goods such as bottled water. It stays empty for everything you cook.

![A new field beside the GST rate](screens/05-product-code.png)

## The business day

### 6. Business day ends at

**Where:** Back office, Settings, Outlet, below the opening hours. **When:** Kosh fills it in, so most owners never touch it. It is 5 am, or 2 hours after closing if you close later than 3 am. If you change the opening hours, it follows, unless you chose a time yourself.

![The new field below the opening hours](screens/06-business-day-ends-at.png)

## The six small parts

### 7. Who agrees?

**Where:** every window that asks for a manager's PIN. **When:** today it always asks for the first manager in the list. If that person is off, nobody can approve. Now you choose the person first.

![Two names to choose from, above the PIN](screens/07-who-agrees.png)

### 8. Take over a table

**Where:** Counter, Tables. **When:** Till 2 worked on table 7 and then lost its connection or broke. Another till may add dishes. To print the bill or take the money, it takes the table over with a manager's PIN.

![A note and the button "Take over with manager PIN"](screens/08-take-over-a-table.png)

### 9. A missing bill

**Where:** Back office, Dashboard, "Needs you". **When:** a till used a bill number, but that bill never arrived, for example because someone cleared the browser. This should be rare.

![A new line "Bill A2409 is missing"](screens/09a-needs-you.png)

![The question: printed, never printed, or there now](screens/09b-missing-bill-question.png)

### 10. Bills that came later

**Where:** Back office, Reports, Z reports. **When:** Till 2 was offline while the day was closed, and its bills came the next morning. The printed report above stays as it was.

![New lines at the end of the Z report](screens/10-came-later.png)

### 11. Removing a device with unsent bills

**Where:** Back office, Settings, Devices and printers. **When:** you remove a till that still holds bills. Today the window says that they are lost. The count is from the last time that the till was online.

![A note: 3 bills on it are not sent yet](screens/11-remove-device.png)

### 12. When nobody answers a guest

**Where:** Guest app. **When:** 5 minutes have passed and nobody accepted the order. The left picture is at a table. The right one is a pickup order that was already paid: the money goes back by itself.

<img src="screens/12a-guest-nobody-answers.png" width="300" alt="At the table: the counter has not answered yet, please ask a waiter"> <img src="screens/12b-guest-money-back.png" width="300" alt="Pickup: we could not take your order, the money goes back">

## From your earlier answers

### 13. The kitchen without internet

**Where:** Counter, "Waiting to sync". **When:** the internet is down. The till shows every order that the kitchen does not have. Someone reads it out and taps "Told the kitchen".

![Orders in large letters with the button "Told the kitchen"](screens/13a-told-the-kitchen.png)

When the connection is back, the kitchen sees on each ticket if it was already told. So nothing is cooked twice.

![Tickets marked "Told at 8:34 pm" and "Sent late, ask before cooking"](screens/13b-kitchen-after-the-outage.png)

The text on the kitchen screen is corrected too. Today it asks for paper KOTs, which do not exist yet.

![The corrected text at the top of the kitchen screen](screens/13c-kitchen-offline-text.png)

### 14. UPI marked as paid by hand

**Where:** Counter, Take payment, UPI. **When:** the money came, but the screen did not move on. The cashier types the 12 digits from the guest's phone.

![A new field for the UPI reference](screens/14-upi-reference.png)

### 15. Card marked as paid by hand

**Where:** Counter, Take payment, Card. **When:** the machine printed a slip, but the screen did not move on. The approval code exists today. The last 4 digits are new.

![A new field for the last 4 digits of the card](screens/15-card-last-digits.png)

### 16. Cancelling a dish that the kitchen has

**Where:** Counter, a bill. **When:** a dish was already sent to the kitchen. After "Ask manager" comes the window of picture 7.

![The question "Was the food wasted?" and the button "Ask manager"](screens/16-was-the-food-wasted.png)

### 17. A printed bill that nobody paid

**Where:** Counter, Day close, Open orders. **When:** a bill is printed and the guest is gone. Each one needs an answer before the day can close.

![New buttons "Not paid" beside "Take payment"](screens/17a-printed-but-not-paid.png)

![The window: on account, or unpaid with a reason](screens/17b-not-paid-window.png)

## Managers in the Back office

### 18. Three new lines in the roles table

**Where:** Back office, Staff, Roles. The roles stay Manager, Cashier, Captain and Chef. The new lines are things a role **may do**, like "See pay" above them.

**Example:** you let Kavita, your manager, into the Back office. May a manager order vegetables, plan who works on Sunday, or see the mobile numbers of your guests? Today no line answers this. With the three lines you decide with a tick. For the manager they start as yes, yes and no.

![Three new lines at the end of the roles table](screens/18-three-new-lines.png)

### 19. Can open the Back office

**Where:** Back office, Staff, a person. **When:** you want to let a manager in, or shut them out again. Kavita then sees only the outlet saved on this page.

![A switch at the end of the person's page](screens/19-can-open-the-back-office.png)

### 20. Who did what

**Where:** Back office, Staff, a new tab for the owner only. **When:** you want to know who cancelled a dish or gave a discount, and who agreed. Nobody can change or delete a line, not even you.

![A list with time, person, what they did, who agreed and where](screens/20-who-did-what.png)

## Found while building phase 5

You said yes to these three on 28 December 2026. They are built.

### 21. Overtime hours

**Where:** Back office, Staff, Pay. **When:** someone worked longer. Until now nobody could enter hours for the column "Overtime". Once the pay is approved, the hours are locked.

**Example:** Deepak stayed 9 hours longer in November. You enter 9, and ₹1,125 more is on the payslip.

![A new button "Add overtime" beside "Give an advance"](screens/21a-add-overtime-button.png)

![The window: person and hours in the month](screens/21b-add-overtime-window.png)

### 22. Joined on

**Where:** Back office, Staff, a person. **When:** you add people who worked for you before Kosh. If you leave it as it is, Kosh counts their pay from the day you add them.

**Example:** you start with Kosh on 10 January and add Pooja, who has worked for you since 2024. Without this field her pay for January starts on the 10th, unless you mark the days before by hand.

![A new date field below the pay](screens/22-joined-on.png)

### 23. Download the poster

**Where:** Back office, Promote, a post. **When:** you want to put the poster on Instagram or your WhatsApp status yourself. Kosh is not connected to these apps in version 1, so the poster has no other way out.

![Two new buttons below the poster](screens/23-download-poster.png)

## Captains help at every table

You asked for this on 29 December 2026.

### 24. A captain accepts a guest's order

**Where:** the captain's phone, "Ready". **When:** guests order on their own phone. Every captain's phone buzzes, and the order still shows at the Counter. Whoever answers first decides. The order then goes to the kitchen and disappears from the other phones.

| Whose table | Colour | Words |
|---|---|---|
| Your own | Yellow | "Your table" |
| Nobody's yet | Yellow | "No captain yet" |
| Another captain's | White | "Pooja's table" |

![Three phones: your table, Pooja's table, a table without a captain](screens/24a-captains-see-guest-orders.png)

**Example:** table 7 is Pooja's, and Pooja is on a break. Arjun accepts the order. The table stays Pooja's, and "Who did what" shows Arjun. If table 5 has no captain, it becomes Arjun's.

**To reject,** the captain chooses a reason, and the guests read it. A dish that ran out is then out of stock for everyone for the rest of the day.

<img src="screens/24b-captain-rejects-an-order.png" width="300" alt="Reasons for rejecting, and which dish ran out">

- **The same rule holds for ready dishes, calls for a waiter and requests for the bill.** Every captain sees them, with the same colours. Before, only the table's own captain did.
- **Pickup orders stay at the Counter,** because rejecting a paid one sends money back.
- **Accepting needs the internet,** so that two people never accept the same order.

### 25. A tip for the captain

**Where:** the guest's bill on their phone, "Take payment" at the Counter and on the captain's phone, and the payslip. **When:** the guests pay.

![Guest's bill: nothing is chosen, then 10% is tapped](screens/25a-guest-adds-a-tip.png)
![Counter: a row for the tip above the QR code](screens/25b-counter-adds-a-tip.png)
![Payslip: tips from guests, 38 bills](screens/25c-tips-on-the-payslip.png)

**Example:** the bill of table 7 is ₹1,588. The guest taps 10%, which is ₹151 of the ₹1,512 before GST. They pay ₹1,739 in one go. The bill stays ₹1,588, and Arjun gets ₹151 with the salary.

- **Nothing is chosen for the guest.** India's consumer authority does not allow a charge that is added by default.
- **The tip is not part of the bill.** It has no GST and does not count as a sale. The accountant should confirm this.
- **All of it goes to the table's captain.** Without a captain, it goes to whoever took the payment.
- **Cash:** a cash tip stays in the drawer until the salary, so the day close expects it there.
- **Refund:** the tip stays with the captain. If the owner voids the bill, the tip goes, too, unless the captain already got it with the salary.
- **Too much by mistake:** a tip is whole rupees and never more than the bill.

### 26. Stars and feedback after paying

**Where:** the guest's phone, and in the Back office Customers, "Feedback". **When:** the bill is paid.

![Three phones: the stars, five stars, two stars](screens/26a-guest-rates-the-visit.png)
![Back office: ratings below 4 stars, and what Kosh suggests](screens/26b-owner-reads-feedback.png)

**Example:** a guest gives 5 stars and writes about the butter chicken. Another guest gives 2 stars, because the naan was cold after 40 minutes. Both appear on Tadka House's page on Kosh. The owner also sees the 2 stars with the bill, and Kosh suggests a second person at the tandoor on Friday and Saturday.

- **1 to 3 stars** also go to the owner, with what Kosh suggests.
- **Google:** no program can write a review for a guest there. Google also forbids asking only happy guests. So everyone gets the same button (29, waiting for your answer).
- **The suggestions:** normal code counts the ratings and the minutes in the kitchen. Gemini gets the words of the guests without names and mobile numbers, and only writes the text.
- **One rating for each bill.** At a table, the phone asks for 30 minutes after paying. A pickup order can be rated for 7 days.

**The restaurant's page (26c and 26d):** the average shows below the name on the menu. A tap opens what guests say.

![Menu with 4.3 stars, and the page with good and bad ratings](screens/26c-what-guests-say.png)
![Back office: hiding a comment that has a phone number in it](screens/26d-hide-a-comment.png)

- **Every rating is public,** whatever the stars. You decided this on 29 December 2026. A page with only good comments would mislead guests.
- **The guest knows it before sending:** "Everyone can read this on Tadka House's page on Kosh." Ratings given before this line exists stay private, and do not count on the page.
- **The first name** shows only if Kosh knows it and the guest ticks the box. Otherwise it says "A guest", and the phone does not offer the box if Kosh knows no name. The page never shows the table, the bill or a mobile number.
- **The owner can hide a comment** only because of insults or private details. The stars stay, the average stays, and guests read that a comment was hidden, and why. The owner can show it again, and still reads it.

### 27. QR codes for tables, in four designs

**Where:** Back office, Settings, "Download QR codes", and the step "Tables" of a new restaurant.

![Window: four designs, which tables, ZIP or PDF](screens/27-qr-codes-for-tables.png)

**Example:** the owner chooses "Your colours" and "ZIP". The file holds "Table T1.png" to "Table T16.png" and "All tables.pdf". A print shop can use it as it is.

- **All designs open the same menu.** A new design does not make the old codes stop working.
- **Every code has its table number on it,** so that nobody mixes them up.
- **A program scans every design** of every table, in the size in which it is printed and much smaller. This is one of our tests.
- **"Your colours" and "Round sticker"** come in six dark colours. This row was not in the picture.
- **The standing card** has the code on both sides. You fold it along the lines and glue one strip.

### 28. Your own Razorpay account

**Where:** Back office, Settings, Payments, and a new last step of the setup. **When:** once, and only if the restaurant has a Razorpay account.

![Settings: a new line for Razorpay](screens/28a-razorpay-in-settings.png)
![Window: how to find the keys, and two fields](screens/28b-connect-razorpay.png)
![Setup: UPI ID, Razorpay and Google on one page](screens/28c-setup-payments-and-google.png)

**Example:** Asha has only a UPI ID. Her QR codes work from the first day, and Biju marks each bill as paid. Two months later she opens a Razorpay account and pastes its two keys. From then on, Kosh sees the payments by itself.

- **The money goes straight to the restaurant.** Kosh never holds it.
- **The secret is encrypted** and never shown again. Kosh asks Razorpay whether the keys work before it saves them.
- **Test keys work, too,** and every payment page then says that it is a test.
- **Live keys are refused for now,** as long as this Kosh holds only sample data. So no real money can move by accident.
- **Not in the picture:** once an account is connected, the button says "Change", and the window has a red "Disconnect". Money for an old payment still goes back through the account it came to.

### 29. The Google review link

**Where:** Back office, Settings, Outlet, and the same step of the setup. **When:** once for each outlet.

![Settings: a field for the Google review link](screens/29-google-review-link.png)

**Example:** the guest of table 7 paid and gave 5 stars. "Write a review on Google" opens the page of Tadka House at Google. Without a link, guests do not see that button.

- **It is the same button for everyone,** whatever the stars, because Google does not allow asking only happy guests.
- **Only a page of Google** can be entered, so that nobody sends your guests somewhere else.

### 30. Where the salary goes

**Where:** Back office, Staff, a person's page. **When:** the owner adds someone, or their account changes.

![A person: bank account, UPI ID or cash](screens/30-where-the-salary-goes.png)

**Example:** Arjun gives his account number and the IFSC code. The bank file for November then has both, so the owner uploads it at the bank without typing.

- **Only the owner sees it.** It is encrypted, never goes to the AI, and is deleted 90 days after the person has left.
- **A manager with "See pay"** gets the bank file without account numbers. People who get cash are not in the file.
- **The name of the bank** comes from Razorpay's free list of branches. It gets only the IFSC code, never the account number.

### 31. Salary paid

**Where:** Back office, Staff, Pay, "Mark paid". **When:** the owner sent the money.

![Window: for which days, when and how it was paid](screens/31-salary-paid.png)

**Example:** the owner paid Arjun ₹15,900 on 2 December from the bank. The payslip then says "Paid on 2 December, bank".

"Mark all 8 paid" opens the same window for everyone who is not paid yet.

### 32. Days that nobody marked

**Where:** Back office, Staff, Pay, "Approve pay". **When:** there are days without a mark and without a sign-in.

![Window: four days, each with the five choices](screens/32-days-nobody-marked.png)

**Example:** Meena cleans and never signs in. She was away on 11 November, and nobody wrote it down. Before the owner approves the pay, Kosh asks, and the owner taps "Absent".

A restaurant that never marks attendance sees every day of that month here. Marking each day in the evening keeps the list short.

### 33. A dish was not served

**Where:** captain's phone, a table, "Not served". Also in the question "Ask for the bill?", when a dish is not served yet. **When:** guests have a dish on the bill that never came.

![Captain's phone: choose the dish, a manager agrees, the bill is lower](screens/33-dish-was-not-served.png)

**Example:** table 9 gets the bill. One Mutton Rogan Josh never came. The captain taps "Not served" and the dish. The manager agrees on their own phone, or types the PIN on the captain's. The bill goes down with the right GST, and the guests pay the new amount.

- **If the bill was printed,** its number is cancelled and a new one takes its place, as always. Both totals stay in the list.
- **One yes is enough.** Before, Kosh asked the manager a second time when the lower bill was printed or paid. This is new at the till, too. Anything more, such as a discount on top, needs another yes.
- **The till** has "Never served" as a reason now.
- **The owner sees it** under "Who did what". If someone cancels far more cooked dishes than usual, the dashboard says so.

## The waitlist

**Example:** it is Saturday, 8:42 pm, and every table is taken. Today someone writes names on paper and walks around to see who is nearly done. With this, they type the name once, and Kosh watches the tables.

### 34. The waitlist on the captain's phone

**Where:** captain's phone, a new tab "Waitlist". **When:** guests come and no table is free.

![Three phones: who waits and for which table, adding a group, seating a group](screens/34-waitlist-on-the-phone.png)

1. **Add a group:** name, how many people, mobile number, and a note if needed. Kosh says at once how long it will take, so the guests hear an honest time.
2. **Kosh plans a table for each group.** Rahul's group of 4 gets T3, because it has 4 seats and its bill is printed already. T5 has 2 seats and is free now, so Neha's group of 2 goes first.
3. **Call, seat, or "They left".** "Call" opens the phone's dialler. "WhatsApp" opens WhatsApp with the message ready: "Your table at Tadka House is ready." Seating opens the table with the name, number and number of guests filled in.

### 35. The waitlist at the counter

**Where:** Counter, Tables, "Waitlist". **When:** the cashier looks after the door.

![Tables, and the waitlist beside them](screens/35-waitlist-at-the-counter.png)

It is the same list as on the phones, and a change shows on all of them at once. A table that is planned for someone says so, such as "For Rahul", so nobody gives it away by mistake.

### 36. Seats at each table

**Where:** Back office, the setup step "Tables", and Settings, Outlet, "Edit tables". **When:** once.

![Setup: a number of seats for each table](screens/36-seats-at-each-table.png)

**Why:** Kosh has to know that T5 has 2 seats and T9 has 6. Today every table of a new restaurant counts as 4 seats, and nobody can change that.

### How Kosh decides

- **When a table will be free** comes from this restaurant's own evenings: how long 2, 4 or 6 people usually stay, on this weekday and at this hour. Then what happens at the table now: dishes still cooking, everything served, bill asked for, bill printed, paid. A new restaurant starts with 60 minutes and gets more exact with every bill.
- **Who gets which table:** the smallest table that fits, and whoever has waited longest first. A table for 6 is kept for a group of 6 if they would wait much longer otherwise. Kosh always says why.
- **The person at the door decides.** They can give any free table to anyone.
- **Our own code does this, not Gemini.** It is there at once, costs nothing, and still works when Gemini is busy.
- **Gemini learns from it at night.** It gets how many groups came, how long they waited and how many left, without names or numbers. So the owner can read: "On Saturday 9 of 31 groups left, most after 25 minutes. 7 of them were 2 people, while tables for 4 had 2 guests. Try two small tables in the hall."

### Rules

- Everyone who may take orders sees and changes the waitlist.
- A seated guest with a number becomes a customer, as when a captain types the number today. Offers still need their own yes.
- Names, numbers and notes on the waitlist are deleted after 30 days. That a group came, and how long it waited, stays for two years.
- A group that nobody took off the list is gone the next day.
- The waitlist needs the internet. Without it, tables and bills go on as always.
- **Later, not now:** guests adding themselves with a QR code, booking a table for another day, putting two tables together for a large group, and automatic WhatsApp messages (Kosh has no WhatsApp number yet).

## Refunds and coupons

**Waiting for approval. Nothing of this is built.**

**Example:** Neha paid ₹1,785 online, and the Keema Matar was bad. She gets ₹452 back.

### 37. Four ways to give money back

**Where:** Back office, Sales, a bill, "Refund".

![The refund window, with and without Razorpay](screens/37-refund-ways.png)

1. **A coupon for the next visit** belongs to her mobile number. No money leaves the restaurant.
2. **Back to her UPI** goes through Razorpay by itself. This way shows only if Razorpay took the payment.
3. **Cash** comes off what the till should have.
4. **By UPI, sent by hand:** the person who sends it types the 12-digit reference.

Nothing is chosen when the window opens, so nobody gives a coupon by accident. Every way makes the GST credit note, as today. An order that the restaurant refuses after the guest paid always goes back by itself, never as a coupon.

### 38. The coupon at the till

**Where:** Counter, when the cashier adds the guest's number.

![A coupon taken off a bill](screens/38-coupon-at-the-till.png)

The coupon counts as a payment, after the GST, because its GST was settled with the credit note. What is left of it stays for the next visit.

### 39. Where is the refund?

**Where:** on the bill in Back office, Sales.

![The steps of a refund, and what to do if Razorpay says no](screens/39-where-is-the-refund.png)

Each step comes from Razorpay, with Razorpay's own number for the guest. If Razorpay says no, the page says why in plain words and offers the other ways.

### 40. A refund from the till

**Where:** Counter, Orders, Completed.

![The refund button at the till](screens/40-refund-at-the-till.png)

The same window opens. The cashier asks, and a manager or the owner agrees on their phone or with the PIN.

## Phase 6 needed no new screen part

Menu photos, Ask Kosh, ideas and offers use the screens of the sample version. Only a few texts are new, for things that the sample never had, such as "This photo did not open. Choose a JPG or PNG file."

## Texts that change

| Where | Today | New |
|---|---|---|
| Counter, day close | "No more bills can be added to today" | "Bills from a till that is offline are added when it is back" |
| Counter, waiting list | New KOTs reach the kitchen over Wi-Fi | "The kitchen screen does not get new orders now" (picture 13) |
| Kitchen screen, offline | "Ask the counter for paper KOTs" | "The counter tells you new orders" (picture 13) |
| Every bill number | "Bill 2412" | "Bill A2412" |
