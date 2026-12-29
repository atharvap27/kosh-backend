"""Giving money back on a finished bill, and voiding a bill that was a mistake. Both make a credit note today."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Row

from kosh import cash, customers, orders
from kosh.billing import credit_notes
from kosh.billing.credit_notes import Chosen, CreditNote, Kind
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.counter import Here, here
from kosh.identity import approvals, devices
from kosh.payments import Method, refunds
from kosh.payments.refunds import Back
from kosh.staff import pay


async def refund(
    context: Context, order_id: UUID, lines: Sequence[tuple[UUID, int]] | None, amount: int, reason: str
) -> CreditNote:
    """Some dishes, or an amount. The server works out what the dishes cost with GST and after the discount."""
    bill = await _lock(context, order_id)
    if bill.state == "unpaid":
        raise refused("Nobody paid this bill, so there is nothing to give back. Void it instead.")
    chosen: list[Chosen] = []
    if lines is not None:
        order = (await orders.find(context, [order_id]))[0]
        position = {line.id: index for index, line in enumerate(order.lines, 1)}
        chosen = [Chosen(position.get(line, 0), quantity) for line, quantity in lines]
        amount = await credit_notes.worth(context, bill, chosen)
    left = bill.total - await credit_notes.given_back(context, bill.id)
    if min(amount, left) <= 0:
        raise refused("Choose what to give back." if left else "This bill is already void or refunded.")
    return await _take_off(context, bill, "refund", min(amount, left), chosen, reason)


async def void(context: Context, order_id: UUID, reason: str) -> CreditNote:
    """The whole bill leaves the sales and the GST. Its number stays in the records."""
    bill = await _lock(context, order_id)
    left = bill.total - await credit_notes.given_back(context, bill.id)
    if left <= 0:
        raise refused("This bill is already void or refunded.")
    note = await _take_off(context, bill, "void", left, [], reason)
    await _give_tips_back(context, bill, await here(context), reason)
    if bill.customer_id and bill.state != "unpaid":
        await customers.not_a_visit(context, bill.customer_id)
    return note


async def _lock(context: Context, order_id: UUID) -> Row[Any]:
    bill = await credit_notes.lock_bill(context, order_id)
    if bill.outlet_id != context.outlet_id:
        raise not_found("This bill")
    return bill


async def _take_off(
    context: Context, bill: Row[Any], kind: Kind, amount: int, chosen: Sequence[Chosen], reason: str
) -> CreditNote:
    outlet = await here(context)
    note = await credit_notes.issue(
        context, bill, kind, amount, chosen, series=outlet.series(None), issued_on=outlet.calendar_day, day=outlet.day, reason=reason
    )  # fmt: skip
    await cash.ensure_day(context, outlet.outlet, outlet.day)
    await _give_money_back(context, bill, note, outlet, reason)
    if bill.customer_id:
        left = bill.total - await credit_notes.given_back(context, bill.id)
        await customers.correct_points(context, bill.customer_id, bill.order_id, left, bill.total)
    action = "bill.voided" if kind == "void" else "bill.refunded"
    await approvals.note(context, action, bill.order_id, None, amount=amount, reason=reason, credit_note=note.short)
    context.changed("bills", "day", "customers")
    return note


async def _give_money_back(context: Context, bill: Row[Any], note: CreditNote, outlet: Here, reason: str) -> None:
    """The way it came, oldest payment first. What is still owed on an account comes off it before any cash is given."""
    left = note.total
    for payment in await refunds.left_of(context, bill.order_id):
        part = min(left, payment.left)
        left -= part
        if payment.method == "later" and part:
            owed = min(part, await customers.owed_for(context, bill.order_id))
            if owed:
                await refunds.give_back(context, note.id, Back(payment.id, owed, "later", False), reason, outlet.day)
                await customers.owe(context, bill.customer_id, bill.order_id, payment.id, -owed, outlet.day)
            part -= owed
        if not part:
            continue
        back, drawer = await _same_way(context, payment, part)
        await refunds.give_back(context, note.id, back, reason, outlet.day, drawer)


async def _give_tips_back(context: Context, bill: Row[Any], outlet: Here, reason: str) -> None:
    """The bill was a mistake, so its tip was, too. A tip that the captain got with their pay already stays."""
    for payment in await refunds.tips_of(context, bill.order_id):
        if await pay.take_tip_back(context, payment.id):
            back, drawer = await _same_way(context, payment, payment.left)
            await refunds.give_tip_back(context, back, reason, outlet.day, drawer)
            context.changed("staff")


async def _same_way(context: Context, payment: Row[Any], amount: int) -> tuple[Back, UUID | None]:
    """The way it came, and the till if it is cash. What was on an account comes from a till, too."""
    method: Method = "cash" if payment.method == "later" else payment.method
    drawer = await _drawer(context, payment.drawer_id) if method == "cash" else None
    return Back(payment.id, amount, method, payment.provider != "by-hand"), drawer


async def _drawer(context: Context, took_it: UUID | None) -> UUID:
    """The till that has the money. If it is gone, the one that is used most."""
    if took_it and await devices.still_paired(context, took_it):
        return took_it
    till = await devices.busiest_till(context) or took_it
    if till is None:
        raise refused("There is no till to take this cash from. Connect one in Settings first.")
    return till
