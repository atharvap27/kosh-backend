"""A bill that a till printed or finished without a connection. What is on the paper counts, whatever happened here meanwhile."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid5, uuid7

from kosh import customers, floor, orders
from kosh.billing import sums
from kosh.core import checks
from kosh.core.context import Context
from kosh.core.problems import Problem
from kosh.counter import Here, here, paying
from kosh.counter.bills import Choice, Company, Sending, begin, changing, priced, print_bill, start_rest, totals_of
from kosh.orders import AddOn, Line, Order
from kosh.payments import Method, Proof


@dataclass(frozen=True)
class PaperLine:
    """A dish as the till has it: `dish` finds it on the menu, and the rest is what the guests saw."""

    dish: Choice
    id: UUID
    add_ons: tuple[AddOn, ...]
    kitchen: orders.KitchenState


@dataclass(frozen=True)
class Paper:
    """A whole bill, so that it never depends on another message."""

    kind: orders.Kind
    table: str | None
    token: str | None
    guests: int
    opened_at: datetime
    lines: tuple[PaperLine, ...]
    rounding: Literal["nearest", "down"]
    service_gst: int
    points_for_rupee: int
    discount: tuple[str, int, str] | None
    points_used: int
    service_charge: int
    online_charge: int
    customer: UUID | None
    company: Company
    totals: sums.Totals


async def pay(
    context: Context, order_id: UUID, method: Method, amount: int, part: UUID | None, proof: Proof, request: UUID | None = None,
    sending: Sending = Sending(), paper: Paper | None = None, tip: int = 0,  # noqa: B008
) -> UUID:  # fmt: skip
    """Takes money. If a till made the bill already, the paper counts. The answer is the order that was paid."""
    if paper is None or not context.sent:
        await paying.record(context, order_id, method, amount, part, proof, request, sending, tip=tip)
        return order_id
    order, totals, extra = await as_printed(context, order_id, paper)
    await paying.record(context, order.id, method, amount, part, proof, request, sending, totals, tip)
    if extra:
        paid = (await orders.find(context, [order.id]))[0]
        await keep_rest(context, paid, extra, is_paid=paid.state != "open")
    return order.id


async def print_paper(context: Context, order_id: UUID, paper: Paper | None) -> tuple[UUID, bool]:
    """The bill, and whether it was printed before."""
    if paper is None or not context.sent:
        bill, is_duplicate = await print_bill(context, order_id)
        return bill.id, is_duplicate
    order, totals, extra = await as_printed(context, order_id, paper)
    bill, is_duplicate = await print_bill(context, order.id, totals)
    await keep_rest(context, order, extra, is_paid=order.state != "open")
    return bill.id, is_duplicate


async def as_printed(context: Context, order_id: UUID, paper: Paper) -> tuple[Order, sums.Totals, list[Line]]:
    """Makes the order what the paper says. The answer is that order, its sums, and the dishes of others that are not on the paper."""
    order = await _order_of(context, order_id, paper)
    if order.state != "open":
        return order, paper.totals, []
    extra = await _take_lines(context, order, paper)
    kind, value, reason = paper.discount or (None, None, None)
    if (order.discount_kind, order.discount_value) != (kind, value):
        order.discount_kind, order.discount_value, order.discount_reason = kind, value, reason
        order.discount_by, order.discount_approval_id = context.person, None
    order.points_used, order.service_charge, order.online_charge = (
        paper.points_used,
        paper.service_charge,
        paper.online_charge,
    )
    if paper.customer != order.customer_id:
        known = await customers.by_ids(context, [paper.customer]) if paper.customer else {}
        order.customer_id = paper.customer if paper.customer in known else None
    order.company_gstin, order.company_name = paper.company.gstin, paper.company.name
    order.company_address = paper.company.address
    await orders.save(context, order)
    context.changed("bills")
    own, told = totals_of(order), paper.totals
    if own != told:
        await checks.add(context, "different-sum", order.id, told.total - own.total, what="total")
    is_sound = told.adds_up and told.subtotal == own.subtotal
    return order, told if is_sound else own, extra


async def _order_of(context: Context, order_id: UUID, paper: Paper) -> Order:
    found = await orders.find(context, [order_id])
    if found and found[0].state in ("open", "closed"):
        return await orders.lock(context, order_id, also_closed=True)
    if found:
        # Someone else joined or deleted it, while guests here paid for it.
        own, order_id = order_id, uuid5(order_id, "again")
        if context.sent and own in context.sent.numbers:
            context.sent.numbers = {**context.sent.numbers, order_id: context.sent.numbers[own]}
        await checks.add(context, "changed-twice", order_id, what="again")
        if await orders.find(context, [order_id]):
            return await orders.lock(context, order_id, also_closed=True)
    outlet = await here(context)
    return await begin(context, outlet, await _new(context, outlet, order_id, paper), till=context.till)


async def _new(context: Context, outlet: Here, order_id: UUID, paper: Paper) -> Order:
    table = None
    if paper.table:
        try:
            table = await floor.table(context, outlet.outlet, paper.table)
        except Problem:
            # The owner removed this table meanwhile. The sale counts all the same.
            table = None
    return Order(
        id=order_id, outlet_id=outlet.outlet, channel="counter", kind=paper.kind, business_day=outlet.day, rounding=paper.rounding,
        service_gst=paper.service_gst, points_for_rupee=paper.points_for_rupee, opened_at=paper.opened_at, opened_by=context.person,
        device_id=context.device, table_id=table, guests=paper.guests, token=paper.token,
    )  # fmt: skip


async def _take_lines(context: Context, order: Order, paper: Paper) -> list[Line]:
    outlet, there, extra = await here(context), {line.id: line for line in order.lines}, []
    wanted = {line.id for line in paper.lines}
    for line in order.lines:
        if line.id not in wanted:
            extra.append(line)
    lines = []
    for printed in paper.lines:
        own = there.get(printed.id)
        if own is None:
            own = replace(await priced(context, outlet, printed.dish), kitchen=printed.kitchen)
        elif own.quantity > printed.dish.quantity:
            extra.append(replace(own, id=uuid7(), quantity=own.quantity - printed.dish.quantity))
        own = replace(own, quantity=printed.dish.quantity, note=printed.dish.note, size=printed.dish.size)
        own.unit_price = own.unit_price if printed.dish.price is None else printed.dish.price
        own.gst_rate = own.gst_rate if printed.dish.gst_rate is None else printed.dish.gst_rate
        if [each.name for each in own.add_ons] != [each.name for each in printed.add_ons]:
            own.add_ons = printed.add_ons
        lines.append(own)
    order.lines = lines
    return extra


async def keep_rest(context: Context, order: Order, extra: Sequence[Line], *, is_paid: bool) -> None:
    """All dishes stay. On a paid bill nothing changes any more, so the others get a bill of their own."""
    if not extra:
        return
    if is_paid:
        await start_rest(context, order, [replace(line, id=uuid7()) for line in extra])
        return
    async with changing(context, order.id) as changed:
        changed.lines += [replace(line, id=uuid7()) for line in extra]
    await checks.add(context, "changed-twice", order.id, what="dishes")
