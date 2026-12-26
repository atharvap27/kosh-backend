# Function map

Every function that the screens may call, and what it becomes in live mode. For whoever builds or reviews the backend; the plan is in [plan.md](plan.md).

**How to read it**

- All addresses start with `/api`. `GET` reads. Everything else writes and carries an `Idempotency-Key`, except sign-in and code checks, which count tries instead.
- **Topic:** for a read, the live event that reloads it. For a write, the live event it sends.
- **Who** is checked on the server:

| Who | Means |
|---|---|
| till | A paired Counter with a signed-in person |
| kitchen | A paired kitchen device with a signed-in person (screen or captain) |
| staff | Till or kitchen |
| device | A paired device, nobody signed in yet |
| guest | A guest's own phone, for its own table visit or orders |
| owner | The owner |
| office: *right* | The owner, or a manager with that right |
| anyone | No sign-in |

In the `/bills` addresses, `{id}` is the order, which has one current bill ([data-model.md](data-model.md), section 6). The rights `stock`, `roster` and `customers` are the three new rows of [plan 4.2](plan.md#42-managers-in-the-back-office). `sales`, `menu`, `pay` and `void` are the existing ones.

## Live channel and connection

| Function | Live version | Who |
|---|---|---|
| `onChange` | Live event. `POST /live/ticket` gives a single-use ticket for 30 seconds, then a WebSocket to `/live` | all |
| `isOnline`, `onConnectionChange` | Stays in the app: did the server answer lately (`GET /health`, or the live channel) | all |
| `getConnection`, `syncNow` | Stays in the app: the list of unsent commands. Sending uses each command's own endpoint; phase 7 adds `POST /sync` for many at once, handled by the same code | till, kitchen |
| no function yet | `POST /till/heartbeat`: every minute the till's last numbers, unsent count and clock, answered with the server's (phase 7) | device |
| no function yet | `GET /till/copy`: what the till needs to work offline (phase 7) | device |

## Sign in, devices and settings at the till

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `getDevice` | `GET /device` | anyone (null if not paired) | devices |
| `pairDevice` | `POST /device/pair` | anyone, limited tries | devices |
| `getTill` | `GET /till` | device | settings |
| `getCounterStaff` | `GET /till/people` | device | staff |
| `getCashier`, `getTillState` | `GET /till/session` | device | session |
| `getLockedUntil` | `GET /people/{id}/lock` | device | session |
| `signIn` | `POST /till/session` | device | session |
| `lockTill` | `POST /till/session/lock` | till | session |
| `getApprovers` | `GET /till/approvers?action=`: the people on this outlet who may agree to it | staff | staff |
| `approveWithManagerPin` | `POST /approvals` with the action, bill and amount: once, 2 minutes. The change itself then carries `X-Kosh-Approval` | staff | none |
| `unlockWithManagerPin` | `POST /people/{id}/unlock` | device + manager's PIN | session |
| `getKitchenStaff` | `GET /kitchen/people` | device | staff |
| `getKitchenSession` | `GET /kitchen/session` | device | session |
| `signInToKitchen` | `POST /kitchen/session` | device | session |
| `chooseWorkplace` | `PUT /kitchen/session/workplace` | kitchen | session |
| `signOutOfKitchen` | `DELETE /kitchen/session` | kitchen | session |
| `getCounterSettings` | `GET /till/settings` | staff | settings |
| `getRights` | `GET /people/{id}/rights` | staff | staff |

## Menu, customers and dues at the till

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `getMenu` | `GET /menu` | staff | menu |
| `getStations` | None: `GET /menu` already names the station of each dish | staff | menu |
| `setInStock` | `PUT /dishes/{code}/stock` | staff with the right | menu |
| `getSuggestion` | `GET /bills/{id}/suggestion` | staff | bills |
| `sortPopular`, `findDishes` | Stays in the app | | |
| `findCustomer` | `POST /till/customers/find` | staff | customers |
| `addCustomer` | `POST /till/customers` | staff | customers |
| `getDues` | `GET /till/customers/{id}/dues` | staff | customers |
| `payDues` | `POST /till/customers/{id}/dues/payments` | till | customers, day |
| `dueTotal` | Stays in the app | | |

The functions keep using the mobile number. The addresses use the customer's ID, because addresses end up in logs.

## Bills

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `getOpenBills`, `getHeldBills`, `getCompletedBills` | `GET /bills?state=open`, `held`, `completed` | staff | bills |
| `getBill` | `GET /bills/{id}` | staff | bills |
| `getTabs`, `openInTab` | `GET /till/tabs`, `PUT /till/tabs/{billId}` | till | bills |
| `getNextBillNumber` | `GET /bills/next-number`, from this till's own series (a preview; `startBill` decides) | staff | bills |
| `startBill` | `POST /bills`. From phase 7 the till gives the number itself | staff | bills |
| `addDish` | `POST /bills/{id}/lines` | staff | bills |
| `setQuantity` | `PUT /bills/{id}/lines/{line}/quantity` | staff | bills |
| `changeDish` | `PUT /bills/{id}/lines/{line}` | staff | bills |
| `cancelSentDish` | `POST /bills/{id}/lines/{line}/cancel` with "wasted?" | staff, approval | bills, kitchen |
| `attachCustomer` | `PUT /bills/{id}/customer`. For a company also GSTIN, name and address | staff | bills |
| `setDiscount` | `PUT /bills/{id}/discount` | staff, approval above the limit | bills |
| `setServiceCharge` | `PUT /bills/{id}/service-charge` | staff | bills |
| `setBillPlace` | `PUT /bills/{id}/place` | staff | bills, tables |
| `holdBill`, `resumeBill` | `POST /bills/{id}/hold`, `/resume` | till | bills |
| `deleteHeldBill` | `POST /bills/{id}/cancel`. A printed bill needs an approval | till | bills |
| `removeEmptyBill` | `DELETE /bills/{id}` (only without dishes) | staff | bills, tables |
| `sendToKitchen` | `POST /bills/{id}/kots` | staff | bills, kitchen |
| `splitBill` | `POST /bills/{id}/split` | staff | bills |
| `setPaymentParts` | `PUT /bills/{id}/parts` | staff | bills |
| `recordPayment` | `POST /bills/{id}/payments`. Names the payment request that it answers, so money that Razorpay already confirmed counts once, and equal parts of two guests are never mixed up. By hand it needs the UPI reference, or the card's last 4 digits and code | staff, approval for "later" above the limit | bills, day, customers |
| `sendEbill` | `POST /bills/{id}/ebill`. Written down, not sent yet: the answer is `false`, and the screen says so | staff | messages |
| `markUnpaid` | `POST /bills/{id}/unpaid`: marks a printed bill unpaid at day close | till, approval | bills, day |
| no function yet | `POST /bills/{id}/take-over`: from an offline or broken till (phase 7) | till, approval | bills |

Any change to a printed bill (dishes, discount, customer, service charge, split, merge) cancels its number on the server and gives a new one ([plan 4.5](plan.md#45-when-a-bill-changes-after-printing)). No endpoint needs an extra step for this.

## Payments and printing

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `requestPayment` | `POST /payment-requests`. The server takes the amount from its own bill | staff | payments |
| `getPaymentStatus` | `GET /payment-requests/{id}`. Also asks Razorpay | staff | payments |
| `print` | `POST /prints`, then `GET /prints/{id}/file`: a PDF for the device that asked. If a captain asks for the bill, the tills see it, and whoever prints it gets the file | staff | bills |
| no function yet | `POST /webhooks/razorpay`: signature checked, each event counted once | Razorpay | payments, bills |
| no function yet | `POST /webhooks/whatsapp`: Meta says if a message arrived. Signature checked | Meta | messages |
| no function yet | `GET /pay/{key}`: the page behind the QR code. With Razorpay's test keys it opens their window, in automatic tests our stand-in | anyone with the link | |

## Tables, orders and waiter calls

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `getTables` | `GET /tables` | staff | tables, bills |
| `seatGuests` | `POST /tables/{id}/seat` | staff | tables, bills |
| `moveTable` | `POST /tables/{id}/move` | staff | tables, bills |
| `mergeTables` | `POST /bills/{id}/merge` | staff | tables, bills |
| `getIncomingOrders` | `GET /orders/incoming` | till | orders |
| `getPickupTimes` | `GET /orders/{id}/pickup-times`, from the real kitchen queue | till | orders, kitchen |
| `acceptOrder` | `POST /orders/{id}/accept` | till | orders, bills, kitchen |
| `undoAccept` | `POST /orders/last-accepted/undo`: only that order, only before the kitchen starts | till | orders, bills, kitchen |
| `rejectOrder` | `POST /orders/{id}/reject`: a paid order's refund starts in the same step | till | orders, menu |
| `pauseOnlineOrders` | `PUT /orders/paused` | till | orders, settings |
| `isForLater`, `refusalReasons` | Stays in the app | | |
| `getWaiterCalls`, `finishWaiterCall` | `GET /waiter-calls`, `POST /waiter-calls/{id}/done` | staff | waiter |
| `callText` | Stays in the app | | |

## Guest

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `findTable` | `POST /guest/scan`: opens a guest visit for that table. The code is not part of the address, so it is in no log | anyone, limited tries | none |
| `getGuestMenu` | `GET /guest/menu`: of the table's visit, or of the pickup restaurant | guest | menu |
| `getGuestRestaurant` | `GET /guest/restaurant` | guest | settings, orders |
| `getTableVisit` | `GET /guest/visit` | guest | visit |
| `placeTableOrder` | `POST /guest/visit/orders` | guest | orders, visit |
| `askForBill` | `POST /guest/visit/bill-request` | guest | bills, visit |
| `callWaiter`, `cancelWaiterCall` | `POST` and `DELETE /guest/visit/waiter-call` | guest | waiter |
| no function yet | `POST /guest/pickup/phone`: gives the phone its key before the first order | anyone, limited tries | none |
| `checkPickupOrder` | `POST /guest/pickup/drafts`: the server's own total and a reserved number | guest | none |
| `placePickupOrder` | `POST /guest/pickup/orders`: "paid" comes from the payment, not from the phone | guest | orders |
| `requestPayment`, in the Guest app | `POST /guest/pickup/drafts/{id}/payment-requests` | guest | none |
| `getPaymentStatus`, in the Guest app | `GET /guest/pickup/payment-requests/{id}`. Also asks Razorpay | guest | orders |
| `payInCheckout` (new) | Opens Razorpay's window, then `POST /guest/pickup/payment-requests/{id}/checkout`: the server checks the signature and asks Razorpay itself | guest | orders |
| `getPickupOrders`, `getPickupOrder` | `GET /guest/pickup/orders`, `/{id}` | guest | orders |
| `getPhone`, `savePhone`, `getCart`, `addToCart`, `setCartQuantity`, `setCartNote`, `takeOrderBack` | Stays in the app, with prices from `getGuestMenu`. The order sends the cart, and the server prices it again. `takeOrderBack` also tells the server that the guest saw the answer: `POST /guest/orders/{id}/seen` | guest | orders |
| `whyNotPlaced` (new) | Stays in the app: which sentence to show | | |
| `isAnotherDay`, `PICKUP` | Stays in the app | | |

The pickup website must know its restaurant. Online and on the laptop there is one public pickup restaurant, named in the settings. Addresses for several restaurants come with real customers.

## Kitchen and captain

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `startKitchen`, `startCaptain` | Stays in the app and does nothing: in live mode dishes never move by themselves | | |
| `getTickets`, `getKitchenSummary` | `GET /kitchen/tickets`, `/summary` | kitchen | kitchen |
| `markReady`, `markNotReady` | `POST /kitchen/lines/ready`, `/not-ready` | staff with the right | kitchen, bills |
| `bringBack` | `POST /kitchen/tickets/{kot}/reopen` | kitchen | kitchen |
| `seeCancelled` | `POST /kitchen/tickets/{kot}/seen` | kitchen | kitchen |
| `sendOrder` | `POST /bills/{id}/kots` with `when`. Waits in the app without a connection | kitchen | bills, kitchen |
| `getKot` | `GET /kots/{number}` | staff | kitchen |
| no function yet | `POST /kots/{id}/told`: "Told the kitchen" (phase 7) | till | kitchen |
| `getOrderHint` | `GET /bills/{id}/hint`, or null | kitchen | none |
| `serveDishes`, `unserveDishes` | `POST /kitchen/lines/served`, `/not-served` | kitchen | kitchen, bills |
| `requestBill`, `cancelBillRequest` | `POST` and `DELETE /bills/{id}/bill-request` | staff | bills |
| `getShift` | `GET /captain/shift`: the signed-in person, whatever name is sent | kitchen | bills |
| `setBuzz` | `PUT /captain/buzz` | kitchen | session |

## Day close

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `getDaySummary` | `GET /day` | till with the right | day, bills |
| `saveCashCount`, `saveCashReason` | `PUT /day/cash-count`, `/cash-reason` | till with the right | day |
| `getCashHint` | `GET /day/cash-hint`: a bill of today with that amount, or null | till with the right | day |
| `allowClosing` | `POST /day/allow`: a manager agrees that this person closes the day | till, approval | day |
| `approveOpenOrders` | `POST /day/approve-open-orders` | till, approval | day |
| `closeDay`, `openNewDay` | `POST /day/close`, `/day/open`. Refused while a printed bill is unpaid. Unsent work of another till counts from phase 7 | till with the right | day, office |
| `payCashOut` | `POST /day/cash-out`: cash paid out, with amount, purpose and note | till | day |

## Back office: sign in and setup

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `getOwner` | `GET /office/session` | anyone (null if signed out) | session |
| `sendCode`, `register` | `POST /office/codes`, `/office/registrations` | anyone, limited | none |
| `getSentCode`, `sendCodeAgain` | `GET /office/codes/current`, `POST .../again` | that browser | none |
| `checkCode` | `POST /office/session` | that browser, 3 tries | session |
| `signOutOwner` | `DELETE /office/session` | signed in | session |
| `getSetup` | `GET /setup` | owner | setup |
| `finishStep`, `saveDetails`, `saveAreas` | `POST /setup/steps/{step}`, `PUT /setup/details`, `/setup/areas` | owner | setup, settings, tables |
| `findGstinOwner` | None in v1: the app checks the format and check digit itself, and nobody looks up the name | owner | none |
| `readMenu` | `POST /menu-imports` with the files, then follows its progress | owner | setup |
| `saveUnsureDishes`, `addSetupDish`, `removeSetupDish` | `POST /setup/dishes/checked`, `POST` and `DELETE /setup/dishes` | owner | setup, menu |
| `addDishes`, `unsureReasons`, `getSampleSheet` | Stays in the app: helpers and an example file | | |
| `getTableQrCodes` | `POST /tables/qr-codes` gives the codes, the app makes the PDF from them | owner | tables |
| `getPairingCode`, `newPairingCode` | `GET` and `POST /pairing-code` | owner | devices |
| `testPrint`, `searchPrinter` | `POST /printers/{id}/test`, `/search` | owner | devices |
| `savePerson`, `removePerson` | `PUT` and `DELETE /people/{id}` | owner | setup, staff |

## Back office: dashboard, suggestions and sales

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `getDashboard` | `GET /office/dashboard` | office: sales | bills, day |
| no function yet | `GET /office/checks`, `POST /office/checks/{id}/answer`: the "Needs checking" list, shown under "Needs you" | owner | office |
| `getOutlets`, `chooseOutlet` | `GET /office/outlets`, `PUT /office/outlets/chosen` | office: any | outlets |
| `addOutlet` | `POST /office/outlets` | owner | outlets |
| `getOutletsOverview` | `GET /office/outlets/overview` | owner | bills |
| `getSectionCounts` | `GET /office/counts` | office: any | office |
| `getIdeas`, `getIdea` | `GET /office/ideas`, `/{id}` | office: sales | ideas |
| `approveIdea`, `dismissIdea`, `bringBackIdea` | `POST /office/ideas/{id}/approve`, `/dismiss`, `/restore` | office: right for what it changes | ideas |
| `getSales`, `getSale` | `GET /office/sales`, `/{id}` | office: sales | bills |
| `refundSale` | `POST /office/sales/{id}/refund` | office: void | bills, day |
| `voidSale` | `POST /office/sales/{id}/void` | office: void + owner's PIN | bills, day |
| `sendSaleOnWhatsApp`, `reprintSale` | `POST /office/sales/{id}/send`, `/print` | office: sales | messages |
| `exportSales`, `sendToAccountant` | `POST /office/sales/export`, `/send-to-accountant` | office: sales | none |
| `refundFor`, `saleStatusName`, `todayRange` | Stays in the app. `refundFor` is a preview; the server decides the amount | | |

`sendToAccountant` sends to the accountant's number, a new field in Settings, Payments. If it is empty, the server refuses and says why.

## Back office: menu

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `getMenuData` | `GET /office/menu` | office: menu | menu |
| `startDish` | `GET /office/menu/next-codes` | office: menu | none |
| `saveDish`, `deleteDish` | `PUT` and `DELETE /office/dishes/{id}`, now with the product code (HSN) | office: menu | menu |
| `setDishInStock` | `PUT /office/dishes/{id}/stock` | office: menu | menu |
| `saveCategory`, `moveCategory`, `deleteCategory` | `PUT /office/categories/{id}`, `/position`, `DELETE` | office: menu | menu |
| `saveAddOn`, `deleteAddOn` | `PUT` and `DELETE /office/add-ons/{id}` | office: menu | menu |
| `savePrices` | `PUT /office/prices` | office: menu | menu |
| `importMenu`, `getMenuImport` | `POST /menu-imports` with the files, `GET /menu-imports/current` | office: menu | menu-import |
| `readPageAgain`, `cancelMenuImport` | `POST /menu-imports/current/pages/{name}/again`, `DELETE /menu-imports/current` | office: menu | menu-import |
| `saveMenuImport` | `POST /menu-imports/current/save` | office: menu | menu |
| `priceAt`, `changePrice` | Stays in the app | | |

## Back office: stock

All need the right *stock*. All writes send the topic `stock`.

| Function | Endpoint |
|---|---|
| `getStock`, `getStockItem` | `GET /office/stock`, `/{id}` |
| `addStockItems`, `readStockSheet` | `POST /office/stock`, `/stock/read-sheet` |
| `adjustStock` | `POST /office/stock/{id}/adjust` |
| `getStockCount`, `saveCountLine`, `finishCount` | `GET /office/stock-count`, `PUT .../lines/{id}`, `POST .../finish` |
| `getOrders`, `getOrder` | `GET /office/purchase-orders`, `/{id}` |
| `startOrder`, `getOrderCover`, `getRunOutWith` | `GET /office/purchase-orders/start`, `POST .../cover`, `GET /office/stock/{id}/run-out` |
| `saveOrder`, `cancelOrder`, `receiveOrder` | `PUT /office/purchase-orders/{id}`, `POST .../cancel`, `.../receive` |
| `getRecipes`, `getRecipe`, `saveRecipe`, `removeRecipe` | `GET /office/recipes`, and `GET`, `PUT`, `DELETE /office/recipes/{dishId}` |
| `getSuppliers`, `saveSupplier`, `paySupplier` | `GET /office/suppliers`, `PUT .../{id}`, `POST .../{id}/payments` |
| `getWastage`, `addWastage` | `GET` and `POST /office/wastage` |
| `getStockSheet`, `quantityText`, `stockUnits`, `stockKinds`, `countPlaces`, `countReasons`, `orderAmount`, `payByFor`, `wastageReasons` | Stays in the app |

A supplier's order becomes "confirmed" only when someone says so. Nobody confirms by himself in live mode.

## Back office: staff

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `getPeople` | `GET /office/people` | office: roster | staff |
| `saveStaff`, `removeStaff`, `setPin` | `PUT` and `DELETE /people/{id}`, `PUT /people/{id}/pin` | owner | staff |
| no function yet | `PUT /people/{id}/office-access`: the manager switch | owner | staff, session |
| no function yet | `GET /office/activity`: who did what | owner | office |
| `getAttendance`, `markAttendance` | `GET` and `PUT /office/attendance` | office: roster | staff |
| `getRoster`, `setShift` | `GET /office/rosters/{monday}`, `PUT .../shifts` | office: roster | staff |
| `fixRoster`, `copyLastWeek`, `publishRoster` | `POST /office/rosters/{monday}/fix`, `/copy`, `/publish` | office: roster | staff, messages |
| `getPay` | `GET /office/pay/{month}` | office: pay | staff |
| `approvePay`, `markPaid`, `giveAdvance` | `POST /office/pay/{month}/approve`, `/paid`, `POST /office/advances` | office: pay | staff |
| `exportPay`, `getBankFile` | `POST /office/pay/{month}/export`, `/bank-file` | office: pay | none |
| `getPayslip`, `sendPayslip` | `GET /office/pay/{month}/payslips/{person}`, `POST .../send` | office: pay | messages |
| `getRoles`, `getRoleNames` | `GET /office/roles` | office: any | staff |
| `saveRoles` | `PUT /office/roles` | owner | staff |
| `peopleToday`, `shiftText`, `needsCaptain`, `putCaptainOnSaturday`, `payMonths`, `roleNames`, `attendanceNames`, `weekText` | Stays in the app | | |

## Back office: customers

All need the right *customers*. All writes send the topic `customers`.

| Function | Endpoint |
|---|---|
| `getCustomers`, `getCustomer` | `GET /office/customers`, `/{id}` |
| `saveCustomer`, `deleteCustomer`, `saveNote`, `setAgreed` | `PUT` and `DELETE /office/customers/{id}`, `PUT .../note`, `.../agreed`. Deleting is refused while money is owed |
| `sendMessage` | `POST /office/customers/messages`: only to people with the tick for offers, with a daily limit. On from v1 |
| `getGroups`, `countGroup`, `addGroup`, `deleteGroup` | `GET /office/groups`, `POST .../count`, `POST`, `DELETE .../{id}` |
| `getLoyalty`, `saveLoyalty` | `GET` and `PUT /office/loyalty` |
| `readContacts`, `getContactImport`, `setContactColumn` | `POST /office/contact-import`, `GET`, `PUT .../columns/{index}` |
| `getWrongContacts`, `addContacts`, `cancelContacts` | `GET .../wrong`, `POST .../save`, `DELETE` |
| `everyone`, `groupsOf`, `visitsEvery`, `pointsWorth`, `contactFields`, `sinceText` | Stays in the app |

## Back office: promote

All need the right *customers*. All writes send the topic `promote`.

| Function | Endpoint |
|---|---|
| `getPromote`, `getPost` | `GET /office/promote`, `/office/posts/{id}` |
| `refuseOffer`, `bringBackOffers` | `POST /office/offers/{id}/refuse`, `/office/offers/restore` |
| `writePost` | `POST /office/posts/write` |
| `startPost`, `savePost`, `deletePost` | `POST /office/posts`, `PUT` and `DELETE /office/posts/{id}` |
| `publishPost`, `unschedulePost` | `POST /office/posts/{id}/publish`, `/unschedule`. v1 offers the poster and the words, and never says "posted" |
| `channelNames`, `captionChanges`, `changeCaption` | Stays in the app. Changing a caption with Gemini comes in phase 6 |

## Back office: reports

| Function | Endpoint | Who | Topic |
|---|---|---|---|
| `getReport`, `exportReport` | `GET /office/reports/{name}`, `POST .../export` | office: sales | bills, day |
| `getDayReport` | `GET /office/day-reports/{day}` | office: sales | day |
| `getGstr1` | `GET /office/gstr1` | office: sales | bills |
| `getWrongGstins`, `fixGstin` | `GET /office/wrong-gstins`, `PUT /office/sales/{id}/gstin`: saved as a correction, the bill itself stays | office: sales | bills |
| `reportNames`, `canCompare`, `usualRange`, `rangeBefore`, `isGstin` | Stays in the app. `isGstin` also learns the check digit | | |

## Back office: settings

All are for the owner. All writes send the topic `settings` or `devices`.

| Function | Endpoint |
|---|---|
| `getOutletSettings`, `saveOutletSettings` | `GET` and `PUT /office/settings/outlet`, now with "Business day ends at" |
| `getBillSettings`, `saveBillSettings`, `printSampleBill` | `GET` and `PUT /office/settings/bill`, `POST .../sample` |
| `getDevices`, `removeDevice` | `GET /office/devices`, `DELETE .../{id}`: signs it out at once; it may only still send what is waiting ([security.md](security.md), section 4). `getDevices` also gives the number of unsent items |
| `setPairingApp` | `PUT /pairing-code/app` |
| `addPrinter`, `testOfficePrinter`, `printerHasPaper` | `POST /printers`, `/{id}/test`, `/{id}/has-paper` |
| `getPaymentSettings`, `savePaymentSettings` | `GET` and `PUT /office/settings/payments`, now with the owner's PIN (never sent back) and the accountant's number |
| `getApps`, `setAppConnected` | `GET /office/apps`, `PUT .../{id}`. Nothing real to connect in v1, so the page says "not available yet" |
| `getPlan`, `getPlanBill`, `changePlan` | `GET /office/plan`, `POST .../bills`, `PUT /office/plan`. No money is taken in v1 |
| `deviceStatus`, `deviceApps`, `planChoices` | Stays in the app |

## Ask Kosh

Owner only. The topic is `conversations`.

| Function | Endpoint |
|---|---|
| `askOffice` | `POST /office/conversations/{id}/questions` |
| `getConversations` | `GET /office/conversations` |
| `editAction`, `approveAction`, `cancelAction`, `undoAction` | `PUT /office/actions/{turnId}`, `POST .../approve`, `/cancel`, `/undo` |
| `officeQuestions` | Stays in the app |

## Sample mode only

These do not exist in live mode: `getSampleControls`, `setSampleControls`, `addSampleOrder`, `sendSampleTicket`, `finishSampleDish`, `cancelSampleTicket`, `moveSampleGuestOn`, `refuseSampleOrder`, `restartSampleDay`, `getSampleCode`, `getOfficeControls`, `setOfficeControls`, `restartOffice`, `getSampleOwnerPin`, `pairSampleDevice`.

A few helpers above are used only inside `shared` and slip out through `export *`. In phase 1 they stop being exported, so the check "live and sample have the same functions" stays clean.
