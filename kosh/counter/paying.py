"""Taking money for a bill, and what happens once it is fully paid."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import structlog

from kosh import billing, cash, customers, orders, payments
from kosh.billing import Part, sums
from kosh.core import checks
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import job
from kosh.core.problems import Problem, not_found, refused
from kosh.core.times import now
from kosh.counter import Here, here, ingredients, online
from kosh.counter.bills import PAID_ELSEWHERE, Sending, check_lower_total, issue, own_number, send_lines, totals_of
from kosh.floor import visits
from kosh.identity import approvals, devices
from kosh.orders import Order
from kosh.payments import Method, Proof, accounts, gateway
from kosh.staff import pay

log = structlog.get_logger("kosh")


async def left_to_pay(context: Context, order: Order) -> int:
    """What a printed bill still needs, or this order as it is now."""
    bill = await billing.current_bill(context, order.id)
    total: int = bill.total if bill else totals_of(order).total
    return max(0, total - await already_paid(context, order.id))


async def already_paid(context: Context, order_id: UUID) -> int:
    return sum(row.counted for row in (await payments.of_orders(context, [order_id]))[order_id])


async def record(
    context: Context,
    order_id: UUID,
    method: Method,
    amount: int,
    part_id: UUID | None,
    proof: Proof,
    request_id: UUID | None = None,
    sending: Sending = Sending(),  # noqa: B008
    printed: sums.Totals | None = None,
    tip: int = 0,
) -> None:
    """Money that a person says came in. The bill completes by itself once it is fully paid.
    `amount` is for the bill, and the guest gave `tip` on top. `printed` are the sums on the paper, if a till made it already."""
    order = await orders.lock(context, order_id, also_closed=True)
    outlet = await here(context)
    request = await payments.request_of(context, request_id) if request_id else None
    if request and (request.order_id, request.mode, request.amount) != (order_id, method, amount + tip):
        raise refused("This payment was asked for something else. Look at the bill again.")
    if request and (request.state == "received" or await payments.is_answered(context, request.id, order_id)):
        # The server heard it from Razorpay, or someone marked it. This is the same money, not more of it.
        context.changed("bills")
        return
    if order.state != "open":
        if not context.sent:
            raise refused("This bill is already paid.")
        await _paid_again(context, order, outlet, method, amount + tip, proof)
        return
    left = printed.total - await already_paid(context, order.id) if printed else await left_to_pay(context, order)
    if amount > left and not context.sent:
        raise refused("This is more than what is left to pay. Look at the bill again.")
    if not order.lines:
        raise refused("This bill has no dishes yet.")
    check_tip(context, tip, max(left, 0) if amount else 0)
    if tip and method == "later":
        raise refused("A tip cannot go on an account.")
    # "Hand over, already paid": the money came earlier.
    if not context.sent:
        _check_proof(method, proof, is_nothing=amount == 0)
    approval = await _on_account(context, order, amount, outlet) if method == "later" else None
    part = await _part(context, order_id, part_id, method, amount)
    if amount:
        payment, extra = await _add(
            context, order, outlet, method, amount, tip, left,
            from_name=part.from_name if part else None, proof=proof, approval=approval,
            drawer=await _drawer(context) if method == "cash" else None, request=request_id,
        )  # fmt: skip
        if extra:
            await checks.add(context, "paid-twice", payment, extra)
        if method == "later" and order.customer_id:
            await customers.owe(context, order.customer_id, order_id, payment, amount, outlet.day)
            context.changed("customers")
    await _finish_if_paid(context, order, outlet, left - amount, sending, printed)


def check_tip(context: Context, tip: int, bill: int) -> None:
    """Someone typed the bill, or a zero too many. What a guest gave already counts."""
    if tip > bill and not context.sent:
        raise refused("The tip is more than the bill. Look at it again.")


async def _add(
    context: Context, order: Order, outlet: Here, method: Method, amount: int, tip: int, left: int, *, taken_by: UUID | None = None,
    **details: Any,
) -> tuple[UUID, int]:  # fmt: skip
    """Money for a bill with its tip. The answer is the payment, and what of it nobody needs and has to go back."""
    # If the bill needed nothing any more, somebody paid it already, with their own tip.
    tip, amount = (tip, amount) if left > 0 or not amount else (0, amount + tip)
    extra = max(0, amount - max(0, left))
    payment = await payments.add(
        context, method=method, amount=amount + tip, extra=extra, tip=tip, day=outlet.day, order=order.id,
        customer=order.customer_id, **details,
    )  # fmt: skip
    person = order.captain_id or context.person or taken_by
    if tip and person:
        await pay.add_tip(context, person, payment, tip, outlet.day)
        context.changed("staff")
    return payment, extra


async def _paid_again(context: Context, order: Order, outlet: Here, method: Method, amount: int, proof: Proof) -> None:
    """Two devices took money for one bill. Both payments stay, and the owner gives one back."""
    if not amount or order.state != "closed":
        raise refused("This bill is already closed.")
    payment = await payments.add(
        context, method=method, amount=amount, extra=amount, day=outlet.day, order=order.id, customer=order.customer_id,
        proof=proof, drawer=await _drawer(context) if method == "cash" else None,
    )  # fmt: skip
    own = own_number(context, order.id)
    if own:
        await billing.cancelled_paper(context, outlet.series(context.till), order.id, PAID_ELSEWHERE, amount)
    await checks.add(context, "paid-twice", payment, amount)
    context.changed("day")


def _check_proof(method: Method, proof: Proof, *, is_nothing: bool = False) -> None:
    """Money that no machine confirmed needs something to compare with the bank."""
    if method == "upi" and not proof.reference:
        raise refused("Type the 12-digit UPI reference from the guest's phone.")
    if method == "card" and not (proof.card_last4 and proof.approval_code):
        raise refused("Type the last 4 digits of the card and the approval code from the slip.")
    if method == "online" and not is_nothing:
        raise refused("Online payments are recorded by themselves.")


async def _drawer(context: Context) -> UUID:
    till = context.till or await devices.busiest_till(context)
    if till is None:
        raise refused("There is no till to keep this cash. Connect one in the Back office first.")
    return till


async def _on_account(context: Context, order: Order, amount: int, outlet: Here) -> UUID | None:
    if "later" not in outlet.details.ways_to_pay:
        raise refused("Nobody can pay later here. The owner can switch it on.")
    if order.customer_id is None:
        raise refused("Add the customer to the bill first.")
    await customers.get(context, order.customer_id, lock=True)
    owed = sum(due.amount for due in await customers.dues(context, order.customer_id)) + amount
    if owed <= outlet.details.later_limit:
        return None
    approval = await approvals.need(context, "over-limit", order.id, amount)
    await approvals.note(context, "account.over-limit", order.id, approval, amount=amount, owes=owed)
    return approval


async def _part(context: Context, order_id: UUID, part_id: UUID | None, method: str, amount: int) -> Part | None:
    """The planned part that this money is for. It is done now."""
    planned = (await billing.parts_of(context, [order_id]))[order_id]
    if part_id:
        part = next((each for each in planned if each.id == part_id), None)
    else:
        part = next((each for each in planned if (each.mode, each.amount) == (method, amount)), None)
    if part:
        await billing.drop_part(context, part.id)
    return part


async def _finish_if_paid(
    context: Context, order: Order, outlet: Here, left: int, sending: Sending = Sending(), printed: sums.Totals | None = None  # noqa: B008
) -> None:  # fmt: skip
    context.changed("bills", "day")
    await cash.ensure_day(context, outlet.outlet, outlet.day)
    if left > 0:
        return
    await send_lines(context, order, outlet, sending)
    bill = await billing.current_bill(context, order.id)
    bill_id = bill.id if bill else await issue(context, order, outlet, printed)
    paid = (await payments.of_orders(context, [order.id]))[order.id]
    await billing.finish(
        context, bill_id, "on-account" if any(row.method == "later" for row in paid) else "paid", outlet.day
    )
    await _note_late(context, outlet, bill_id)
    if order.customer_id:
        loyalty = await customers.loyalty(context)
        earned = totals_of(order).total // loyalty.paise_for_point if loyalty.is_on else 0
        await customers.visited(context, order.customer_id, order.id, earned, order.points_used)
        context.changed("customers")
    orders.close(context, order, "closed", outlet.at)
    await _leave(context, order)
    await ingredients.sold(context, order.id, outlet.day)
    await billing.save_parts(context, order.id, [])


async def _note_late(context: Context, outlet: Here, bill: UUID) -> None:
    """The Z report of a closed day stays as it is. What comes later is listed below it."""
    if context.sent:
        day = await cash.day_row(context, outlet.outlet, outlet.day)
        if day and day.closed_at:
            await checks.add(context, "late", bill)


async def _leave(context: Context, order: Order) -> None:
    """The order is closed. Once nothing else is open at its table, the guests' phones stop too."""
    await orders.save(context, order)
    await orders.hide_tab(context, order.id)
    if order.table_id and not await orders.at_table(context, order.table_id):
        await visits.paid(context, order.table_id)


async def mark_unpaid(context: Context, order_id: UUID, reason: str) -> None:
    """The guest left without paying. The sale and its GST count all the same."""
    order = await orders.lock(context, order_id)
    bill = await billing.current_bill(context, order_id)
    if bill is None:
        raise refused("Only a printed bill can be marked as not paid. Cancel this one instead.")
    outlet, left = await here(context), await left_to_pay(context, order)
    approval = await approvals.need(context, "unpaid", order_id, left)
    await approvals.note(context, "bill.unpaid", order_id, approval, amount=left, reason=reason)
    await cash.ensure_day(context, outlet.outlet, outlet.day)
    await billing.finish(context, bill.id, "unpaid", outlet.day, reason, approval)
    await _note_late(context, outlet, bill.id)
    orders.close(context, order, "closed", outlet.at, reason)
    await _leave(context, order)
    await ingredients.sold(context, order.id, outlet.day)
    context.changed("bills", "day")


async def save_parts(context: Context, order_id: UUID, parts: list[Part]) -> None:
    order = await orders.lock(context, order_id)
    if parts and not context.sent and sum(part.amount for part in parts) != await left_to_pay(context, order):
        raise refused("The parts do not add up to what is left to pay. Split the bill again.")
    await billing.save_parts(context, order_id, parts)
    context.changed("bills")


async def pay_dues(
    context: Context, customer: UUID, method: Method, amount: int, proof: Proof, *, is_owner_sure: bool = False
) -> None:
    """Money for old bills. It is not a new sale. In the Back office nobody has to type a reference: they looked at the bank already."""
    if not is_owner_sure:
        _check_proof(method, proof)
    await customers.get(context, customer, lock=True)
    outlet = await here(context)
    await cash.ensure_day(context, outlet.outlet, outlet.day)
    payment = await payments.add(
        context, method=method, amount=amount, day=outlet.day, customer=customer, proof=proof,
        drawer=await _drawer(context) if method == "cash" else None,
    )  # fmt: skip
    await customers.pay_dues(context, customer, payment, amount, outlet.day)
    context.changed("customers", "day")


# ---------- payments through Razorpay
@dataclass(frozen=True)
class Asked:
    request: UUID
    # For the QR code. "/api/pay/…" is our own payment page, and "upi:" is the restaurant's UPI ID.
    link: str
    expires: datetime
    amount: int
    # What Razorpay Checkout needs in the browser of a guest.
    their_order: str | None = None
    key_id: str = ""

    @property
    def is_by_hand(self) -> bool:
        return self.link.startswith("upi:")


async def ask(context: Context, order_id: UUID, mode: str, amount: int, tip: int) -> Asked:
    order, outlet = await orders.lock(context, order_id), await here(context)
    if not 0 < amount <= await left_to_pay(context, order):
        raise refused("The bill changed. Look at the amount again.")
    check_tip(context, tip, amount)
    if mode not in outlet.details.ways_to_pay:
        raise refused("This restaurant does not take this kind of payment.")
    if await billing.current_bill(context, order_id) is None:
        # Before the guest pays, not after.
        await check_lower_total(context, order)
    number = await billing.number_of(context, order_id)
    note = f"Bill {number.short}" if number else "Bill"
    asked = await payments.ask(context, order_id, "card" if mode == "card" else "upi", amount + tip, note, tip=tip)
    link = f"/api/pay/{asked.key}"
    if asked.key is None:
        name = "".join(letter if letter.isalnum() else "%20" for letter in outlet.details.name)
        link = f"upi://pay?pa={outlet.details.upi_id}&pn={name}&am={(amount + tip) / 100:.2f}&cu=INR&tn={note.replace(' ', '%20')}"
    return Asked(asked.request, link, asked.expires, amount + tip, asked.their_order, asked.key_id)


async def state_of(context: Context, request_id: UUID, *, at_once: bool = False) -> str:
    """Webhooks cannot reach a laptop and may get lost, so this also asks the payment company. `at_once` when there is news."""
    request = await payments.request_of(context, request_id, lock=True)
    if request is None:
        raise not_found("This payment")
    if request.state == "received" or (request.state == "expired" and not at_once):
        return str(request.state)
    is_over = request.expires_at <= now()
    recently = request.asked_provider_at and (now() - request.asked_provider_at).total_seconds() < 2
    if request.provider != "none" and (at_once or is_over or not recently):
        try:
            answer = await accounts.ask(
                context, request.provider, request.account_id,
                lambda account: gateway.look(account, request.provider_order_id, request.amount),
            )  # fmt: skip
        except gateway.NotReachable:
            return "waiting" if not is_over else "expired"
        if answer.state == "received":
            await receive(context, request_id, answer.their_payment)
            return "received"
        await payments.note_state(context, request_id, "expired" if is_over else answer.state)
        return "expired" if is_over else answer.state
    if is_over:
        await payments.note_state(context, request_id, "expired")
        return "expired"
    return str(request.state)


async def checked_out(context: Context, request_id: UUID, their_payment: str, signature: str) -> str:
    """Razorpay Checkout told a guest's browser that it is done. First its signature, then Razorpay itself has to agree."""
    row = await payments.request_of(context, request_id)
    account = await accounts.of_request(context, row) if row else None
    if not row or not account or not gateway.is_signed(account, row.provider_order_id, their_payment, signature):
        raise Problem(400, "wrong-signature", "This did not come from Razorpay.")
    return await state_of(context, request_id, at_once=True)


async def receive(context: Context, request_id: UUID, their_payment: str) -> None:
    """Razorpay confirmed this money. It counts once, however often and however late we hear it."""
    request = await payments.request_of(context, request_id)
    if request is None:
        raise not_found("This payment")
    if request.order_request_id:
        await online.money_came(context, request, their_payment)
        return
    order = await orders.lock_any(context, request.order_id)
    if await payments.is_known(context, their_payment):
        return
    await payments.note_state(context, request_id, "received")
    by_hand = await payments.marked_by_hand(context, request)
    if by_hand:
        await payments.confirm(context, by_hand, request, their_payment)
        context.changed("bills", "day")
        return
    outlet = await here(context)
    left = await left_to_pay(context, order) if order.state == "open" else 0
    amount = request.amount - request.tip
    part = await _part(context, order.id, None, request.mode, amount)
    payment, extra = await _add(
        context, order, outlet, "upi", amount, request.tip, left, taken_by=request.person_id,
        from_name=part.from_name if part else None, request=request_id, provider=request.provider, provider_payment=their_payment,
    )  # fmt: skip
    if extra:
        log.warning("extra payment", payment=str(payment))
        await checks.add(context, "extra-payment", payment, extra)
        context.changed("day")
    if left > 0:
        await _finish_if_paid(context, order, outlet, max(0, left - amount))


@job("payments.look")
async def look(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    async with database.transaction(restaurant) as tx:
        context, request = Context(tx, restaurant=restaurant), UUID(details["request"])
        row = await payments.request_of(context, request)
        if row is None:
            return
        context.outlet = row.outlet_id
        await state_of(context, request, at_once=True)
    await context.after_saving()


async def look_at_waiting(database: Database) -> None:
    """For the clock, when no screen asks and no webhook comes."""
    async with database.transaction() as tx:
        waiting = await payments.waiting(tx)
    for request, restaurant in waiting:
        await look(database, restaurant, {"request": str(request)})
