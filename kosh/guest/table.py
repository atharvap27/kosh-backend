"""Guests at a table: ordering, asking for the bill and calling a waiter. They see their own table only."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Row

from kosh import billing, kitchen, orders, payments
from kosh.core.context import Context
from kosh.core.problems import Problem, not_found
from kosh.core.redis import limit
from kosh.counter import here, online, paying
from kosh.counter.bills import Choice, changing, totals_of
from kosh.floor import visits
from kosh.guest import check_takes_orders, new_request, no
from kosh.identity import people
from kosh.orders import Order, requests
from kosh.orders.requests import Request

MOST_WAITING = 4


def visit_over() -> Problem:
    return Problem(401, "visit-over", "Scan the code on your table again.")


async def _my_visit(context: Context) -> Row[Any]:
    visit = await visits.visit(context, context.visit) if context.visit else None
    if visit is None:
        raise visit_over()
    return visit


@dataclass(frozen=True)
class Seen:
    """What a phone at a table shows."""

    table: str
    waiter: str | None
    open: list[Order]
    waiting: list[Request]
    refused: Request | None
    call: Row[Any] | None
    placed_at: datetime | None
    accepted_at: datetime | None
    paid: Order | None


async def look(context: Context) -> Seen:
    visit = await _my_visit(context)
    own = await requests.of_visit(context, visit.id)
    at_table = await orders.at_table(context, visit.table_id)
    waiting = await requests.waiting_at(context, visit.table_id)
    finished = await orders.finished_at(context, visit.table_id, visit.started_at)
    if finished:
        # These guests have paid. Whoever sat down since may be someone else, so only their own new orders count.
        paid_at, mine = finished[-1].closed_at or visit.started_at, {request.order_id for request in own}
        at_table = [order for order in at_table if order.id in mine or order.opened_at < paid_at]
        waiting = [request for request in waiting if request.visit_id == visit.id]
    ids = [order.id for order in at_table]
    accepted, sent = await requests.accepted_for(context, ids), await kitchen.last_sent(context, ids)
    newest = accepted[-1] if accepted else None
    captain = next((order.captain_id for order in at_table if order.captain_id), None)
    waiter = (await people.names(context, [captain])).get(captain) if captain else None
    return Seen(
        table=visit.table_name,
        waiter=waiter.split(" ")[0] if waiter else None,
        open=at_table,
        waiting=waiting,
        refused=next((request for request in reversed(own) if request.state == "refused"), None),
        call=await visits.call_of(context, visit.table_id),
        placed_at=waiting[0].placed_at if waiting else newest.placed_at if newest else sent,
        accepted_at=None if waiting else newest.answered_at if newest else sent,
        paid=finished[-1] if finished and not at_table and not waiting else None,
    )


async def order(context: Context, choices: Sequence[Choice], note: str) -> None:
    visit, outlet = await _my_visit(context), await here(context)
    await limit(f"guest-order:{visit.id}", 20, 600, "That were many orders. Please ask a waiter.")
    if not (await check_takes_orders(context, outlet)).is_open:
        no("closed", "The restaurant is closed now.")
    # Two phones at one table wait for each other, so that the limit holds.
    await orders.lock_tables(context, visit.table_id)
    if len(await requests.waiting_at(context, visit.table_id)) >= MOST_WAITING:
        no("too-many", "Your earlier orders are still waiting for the counter. Please ask a waiter.")
    request = await new_request(context, outlet, "table-qr", choices, note)
    request.table_id, request.visit_id = visit.table_id, visit.id
    await online.place(context, request, outlet)
    await requests.add(context, request)


async def ask_for_bill(context: Context, pay_by: str, tip: int) -> bool:
    """False while a captain is still adding dishes to it."""
    outlet = await here(context)
    if pay_by not in outlet.details.ways_to_pay:
        no("way", "The restaurant does not take this kind of payment.")
    mine = [each for each in (await look(context)).open if each.lines]
    if not mine:
        no("no-bill", "There is no bill for this table yet.")
    if tip > sum(totals_of(each).total for each in mine):
        no("tip", "The tip is more than the bill. Please look at it again.")
    for order_id in [each.id for each in mine]:
        async with changing(context, order_id) as changed:
            if changed.unsent:
                return False
            changed.asked_at, changed.asked_by, changed.asked_pay_by = outlet.at, None, pay_by
            # A table with two bills gives one tip.
            changed.asked_tip = tip if order_id == mine[0].id else 0
    return True


# ---------- paying on the guest's own phone
async def ask_for_money(context: Context, order_id: UUID) -> paying.Asked:
    """All that is left of a bill that the guests asked for, with the tip they chose."""
    visit = await _my_visit(context)
    await limit(f"guest-pay:{visit.id}", 20, 600, "Too many tries. Please ask a waiter.")
    order = next((each for each in (await look(context)).open if each.id == order_id), None)
    if order is None:
        raise not_found("This bill")
    if order.asked_at is None and await billing.current_bill(context, order_id) is None:
        no("not-asked", "Ask for the bill first.")
    left, paid = await paying.left_to_pay(context, order), await paying.already_paid(context, order_id)
    # The tip goes with the first payment, as on the captain's phone.
    tip = order.asked_tip if not paid and order.asked_tip <= left else 0
    return await paying.ask(context, order_id, "upi", left, tip)


async def _check_mine(context: Context, payment_request: UUID) -> None:
    visit, row = await _my_visit(context), await payments.request_of(context, payment_request)
    found = await orders.find(context, [row.order_id]) if row and row.order_id else []
    if not found or found[0].table_id != visit.table_id:
        raise not_found("This payment")


async def state_of(context: Context, payment_request: UUID) -> str:
    await _check_mine(context, payment_request)
    return await paying.state_of(context, payment_request)


async def checked_out(context: Context, payment_request: UUID, their_payment: str, signature: str) -> str:
    await _check_mine(context, payment_request)
    return await paying.checked_out(context, payment_request, their_payment, signature)


async def call_waiter(context: Context, need: str) -> None:
    visit = await _my_visit(context)
    await limit(f"guest-call:{visit.id}", 20, 600, "Please wave to a waiter.")
    await visits.call(context, visit.table_id, need)


async def take_back_call(context: Context) -> None:
    await visits.take_back_call(context, (await _my_visit(context)).table_id)
