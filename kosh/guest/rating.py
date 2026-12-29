"""A guest says how it was, once the bill is paid."""

from collections.abc import Sequence
from datetime import timedelta

from kosh.assistant import advice
from kosh.core.context import Context
from kosh.counter import here
from kosh.customers import feedback
from kosh.customers.feedback import Reason
from kosh.guest import no, pickup, table
from kosh.orders import Order, find

STAYS_OPEN = timedelta(days=7)


async def of_table(context: Context, stars: int, reasons: Sequence[Reason], words: str) -> None:
    await _rate(context, (await table.look(context)).paid, stars, reasons, words)


async def of_pickup(context: Context, number: str, stars: int, reasons: Sequence[Reason], words: str) -> None:
    request = await pickup.one(context, number)
    found = await find(context, [request.order_id]) if request and request.order_id else []
    await _rate(context, found[0] if found else None, stars, reasons, words)


async def _rate(context: Context, order: Order | None, stars: int, reasons: Sequence[Reason], words: str) -> None:
    outlet = await here(context)
    if order is None or order.closed_at is None or order.closed_at < outlet.at - STAYS_OPEN:
        no("not-now", "You can rate a visit for 7 days after paying.")
    is_first = await feedback.give(context, order.id, stars, reasons, words, outlet.day)
    # With "orders", every phone at the table stops asking.
    context.changed("customers", "orders")
    if is_first and stars < feedback.HAPPY:
        await advice.ask(context)
