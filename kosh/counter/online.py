"""Orders from guests' phones: the counter says yes or no, and for tables also any captain. A yes makes them part of a bill and sends them to the kitchen."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid7

import structlog
from sqlalchemy import Row

from kosh import customers, floor, kitchen, menu, orders, payments, restaurants
from kosh.core import checks
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.problems import not_allowed, refused
from kosh.core.times import now
from kosh.counter import Here, here
from kosh.counter.bills import begin, changing, close_unused, send_lines, totals_of
from kosh.floor import visits
from kosh.identity import approvals, people
from kosh.kitchen import Cancelled
from kosh.orders import Line, Order, requests
from kosh.orders.requests import NOBODY_ANSWERED, NOBODY_ANSWERED_LATER, Request
from kosh.payments import refunds
from kosh.restaurants import opening

log = structlog.get_logger("kosh")
ANSWER_WITHIN = timedelta(minutes=5)
# After opening, for paid orders that came while the restaurant was closed.
ANSWER_AFTER_OPENING = timedelta(minutes=10)
UNDO_WITHIN = timedelta(minutes=2)
LATER = "Pickup on another day"
TAKEN_BACK = "Accepted by mistake"


# ---------- coming in
async def place(context: Context, request: Request, outlet: Here) -> None:
    """From now on the counter sees it. The order must be saved already, or be added right after."""
    request.state, request.placed_at = "waiting", outlet.at
    hours = await opening.rows(context, outlet.outlet)
    opens = opening.current(hours, outlet.at, outlet.opening_day, outlet.zone, "closes").opens
    request.answer_by = outlet.at + ANSWER_WITHIN if opens <= outlet.at else opens + ANSWER_AFTER_OPENING
    context.changed("orders")


async def money_came(context: Context, asked: Row[Any], their_payment: str) -> None:
    """The payment company confirmed money for an order that is not on a bill yet. The order places itself."""
    request = await requests.lock_by_id(context, asked.order_request_id)
    if await payments.is_known(context, their_payment):
        return
    await payments.note_state(context, asked.id, "received")
    outlet = await here(context)
    payment = await payments.add(
        context, method="online", amount=asked.amount, day=outlet.day, order_request=request.id, request=asked.id,
        provider=asked.provider, provider_payment=their_payment,
    )  # fmt: skip
    if request.state == "draft":
        await place(context, request, outlet)
        await requests.save(context, request)
        return
    # Paid a second time, or for something that the guest had given up. Nobody waits for this money.
    log.warning("money for an order that did not need it", order=request.number)
    await refunds.start(context, payment, "Paid, but not needed", outlet.day)
    if request.state == "dropped":
        request.placed_at, request.reason = outlet.at, NOBODY_ANSWERED_LATER
        requests.answer(context, request, "refused", outlet.at)
        await requests.save(context, request)
    else:
        await checks.add(context, "paid-twice", payment, asked.amount)


# ---------- who answers
def may_answer(context: Context, request: Request) -> bool:
    """A captain's phone answers for every table. Pickup stays at the till, where the money goes back if it is refused."""
    return context.till is not None or request.table_id is not None


async def _lock_waiting(context: Context, number: str) -> Request:
    """For an answer. Of two people who answer at once, the second reads who was first."""
    request = await requests.lock_by_number(context, number)
    if not may_answer(context, request):
        raise not_allowed()
    if request.state in ("accepted", "refused") and request.answered_by:
        name = (await people.names(context, [request.answered_by]))[request.answered_by].split()[0]
        said = "accepted" if request.state == "accepted" else "rejected"
        raise refused(f"{name} has already {said} {await _what(context, request)}.")
    if request.state != "waiting":
        raise refused(f"Order {number} is no longer waiting.")
    return request


async def _what(context: Context, request: Request) -> str:
    """ "the order of table 7" or "pickup K-1040" """
    if request.table_id is None:
        return f"pickup {request.number}"
    table = (await floor.names(context, [request.table_id]))[request.table_id]
    return f"the order of table {table.removeprefix('T')}"


async def _note(context: Context, action: str, request: Request, subject: UUID, **after: object) -> None:
    what = await _what(context, request)
    await approvals.note(context, action, subject, None, amount=request.total, what=what, **after)


# ---------- yes
async def accept(context: Context, number: str, ready_at: datetime | None) -> tuple[UUID, int | None]:
    """The answer is the bill, and the number of the KOT, or None for an order that is cooked on another day."""
    request = await _lock_waiting(context, number)
    outlet = await here(context)
    lines = [replace(line, id=uuid7()) for line in request.lines]
    if request.note:
        lines[0].note = request.note
    if request.table_id:
        kot, order_id = await _onto_table(context, request, request.table_id, lines, outlet)
    else:
        kot, order_id = await _for_pickup(context, request, lines, ready_at, outlet)
    requests.answer(context, request, "accepted", outlet.at)
    request.order_id = order_id
    await requests.save(context, request)
    if request.visit_id:
        await visits.go_on(context, request.visit_id)
    await _note(context, "order.accepted", request, order_id)
    context.changed("bills")
    return order_id, kot


async def _onto_table(
    context: Context, request: Request, table: UUID, lines: Sequence[Line], outlet: Here
) -> tuple[int | None, UUID]:
    await orders.lock_tables(context, table)
    at_table = await orders.at_table(context, table)
    order_id = at_table[0].id if at_table else (await _new_order(context, request, outlet, table_id=table)).id
    async with changing(context, order_id) as order:
        # A table that is nobody's belongs to the captain who accepts. Anyone else only helps.
        if order.captain_id is None and context.till is None:
            order.captain_id = context.person
        return await send_lines(context, order, outlet, only=lines), order_id


async def _for_pickup(
    context: Context, request: Request, lines: Sequence[Line], ready_at: datetime | None, outlet: Here
) -> tuple[int | None, UUID]:
    customer = await customers.add(context, request.mobile, request.customer_name) if request.mobile else None
    if customer:
        context.changed("customers")
    told = ready_at or request.asked_for
    is_later = request.asked_for is not None and request.asked_for >= outlet.ends_at
    new = await _new_order(
        context, request, outlet, token=request.number, ready_at=told, customer_id=customer.id if customer else None
    )
    if request.prepaid:
        await payments.give_order(context, request.id, new.id)
    kot = None
    async with changing(context, new.id) as order:
        if is_later:
            order.lines = list(lines)
            order.held_at, order.held_by, order.hold_reason = outlet.at, context.person, LATER
        else:
            kot = await send_lines(context, order, outlet, only=lines)
        # The time that the guest is told, not the usual cooking time.
        order.ready_at = told
        if totals_of(order).total != request.total:
            raise RuntimeError("The bill differs from what the guest agreed to")
    return kot, new.id


async def _new_order(context: Context, request: Request, outlet: Here, **more: Any) -> Order:
    return await begin(context, outlet, Order(
        id=uuid7(), outlet_id=outlet.outlet, channel=request.source, kind="dine-in" if request.table_id else "pickup",
        business_day=outlet.day, rounding=request.rounding, service_gst=request.service_gst,
        points_for_rupee=request.points_for_rupee, online_charge=request.online_charge, opened_at=outlet.at,
        opened_by=context.person, device_id=context.device, **more,
    ))  # fmt: skip


async def undo(context: Context) -> None:
    """Takes back what this person accepted last. The guest waits again, and the kitchen sees that nobody wants the food."""
    request = await requests.lock_last_accepted(context, now() - UNDO_WITHIN)
    if request is None or request.order_id is None or request.answered_at is None or not may_answer(context, request):
        raise refused("There is nothing to take back. Cancel the dishes on the bill instead.")
    order = await orders.lock(context, request.order_id)
    if await kitchen.has_started(context, order.id, request.answered_at):
        raise refused("The kitchen has already started. Cancel the dishes on the bill instead.")
    if request.prepaid:
        await payments.give_order(context, request.id, None)
    if request.table_id:
        await _off_table(context, request, order)
    else:
        await close_unused(context, order, TAKEN_BACK)
    await approvals.note(context, "order.taken-back", order.id, None, amount=request.total, number=request.number)
    request.state, request.order_id, request.answered_at, request.answered_by = "waiting", None, None, None
    # The counter gets its time again, so that a paid order does not go back at this moment.
    request.answer_by = now() + ANSWER_WITHIN
    await requests.save(context, request)


async def _off_table(context: Context, request: Request, order: Order) -> None:
    async with changing(context, order.id) as changed:
        for position, line in enumerate(request.lines):
            sent = replace(line, note=request.note or line.note) if position == 0 else line
            own = next(
                (each for each in changed.lines if each.is_like(replace(sent, kitchen="cooking"))
                 and each.add_ons == sent.add_ons and each.quantity >= sent.quantity),
                None,
            )  # fmt: skip
            if own is None:
                raise refused("The bill has changed since. Cancel the dishes on the bill instead.")
            why = Cancelled(TAKEN_BACK, False, None)
            await kitchen.cancel(context, order.id, own.dish_id, own.details, sent.quantity, why)
            orders.take_off(changed, own, sent.quantity)
    # Its only dishes were these, so the table was free before.
    if not changed.lines and changed.channel == "table-qr":
        await close_unused(context, changed, TAKEN_BACK)
    context.changed("kitchen")


# ---------- no
async def refuse(context: Context, number: str, reason: str, out: Sequence[int]) -> None:
    """The guest reads the reason. Dishes that ran out are out of stock for the rest of the day, for everyone."""
    request, outlet = await _lock_waiting(context, number), await here(context)
    request.dishes_out = sorted({line.code for line in request.lines} & set(out))
    for code in request.dishes_out:
        await menu.set_out(context, outlet.outlet, code, outlet.at, outlet.ends_at)
        context.changed("menu")
    await _refuse(context, request, reason, outlet)
    await _note(context, "order.refused", request, request.id, reason=reason)


async def _refuse(context: Context, request: Request, reason: str, outlet: Here) -> None:
    request.reason = reason
    requests.answer(context, request, "refused", outlet.at)
    await requests.save(context, request)
    payment = await payments.of_order_request(context, request.id) if request.prepaid else None
    if payment:
        await refunds.start(context, payment, reason, outlet.day)


async def give_up(database: Database) -> None:
    """For the clock: paid orders that nobody answered go back, and orders that nobody paid for are forgotten."""
    async with database.transaction() as tx:
        rows = await tx.all("select * from orders.unanswered_requests()")
    for row in rows:
        async with database.transaction(row.restaurant_id) as tx:
            context = Context(tx, restaurant=row.restaurant_id)
            request = await requests.lock_by_id(context, row.id)
            context.outlet = request.outlet_id
            if request.state == "draft":
                request.state = "dropped"
                await requests.save(context, request)
            elif request.state == "waiting" and request.answer_by and request.answer_by <= now():
                in_time = request.placed_at and request.answer_by - request.placed_at <= ANSWER_WITHIN
                reason = NOBODY_ANSWERED if in_time else NOBODY_ANSWERED_LATER
                await _refuse(context, request, reason, await here(context))
        await context.after_saving()


async def pause(context: Context, paused: bool) -> None:
    await restaurants.pause_online_orders(context, context.outlet_id, now() if paused else None)
    context.changed("orders", "settings")


# ---------- when it can be ready
@dataclass(frozen=True)
class PickupTimes:
    choices: list[datetime]
    suggested: datetime
    open_tickets: int
    mains_minutes: int


STEP = timedelta(minutes=5)
SOONEST = timedelta(minutes=10)
AROUND = [timedelta(minutes=minutes) for minutes in (-20, -10, 0, 15)]


async def pickup_times(context: Context, number: str) -> PickupTimes:
    """Never sooner than the kitchen usually takes now."""
    request = await _lock_waiting(context, number)
    outlet = await here(context)
    tickets, minutes = await kitchen.queue(context)
    asked = request.asked_for or outlet.at
    soonest = _rounded_up(outlet.at + timedelta(minutes=minutes))
    suggested = max(asked, soonest)
    around = [suggested + each for each in AROUND]
    choices = sorted({each for each in around if each >= outlet.at + SOONEST} | {asked, suggested})
    return PickupTimes([each for each in choices if each >= outlet.at], suggested, tickets, minutes)


def _rounded_up(at: datetime) -> datetime:
    seconds = STEP.total_seconds()
    return datetime.fromtimestamp(-(-at.timestamp() // seconds) * seconds, at.tzinfo)
