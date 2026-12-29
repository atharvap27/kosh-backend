"""A guest says how it was, once the bill is paid."""

from datetime import timedelta

from kosh.assistant import advice
from kosh.core.context import Context
from kosh.counter import here
from kosh.customers import feedback
from kosh.customers.feedback import Said
from kosh.guest import no, pickup, table
from kosh.orders import Order, find

STAYS_OPEN = timedelta(days=7)


async def of_table(context: Context, said: Said) -> None:
    await _rate(context, (await table.look(context)).paid, said)


async def of_pickup(context: Context, number: str, said: Said) -> None:
    request = await pickup.one(context, number)
    found = await find(context, [request.order_id]) if request and request.order_id else []
    await _rate(context, found[0] if found else None, said)


async def _rate(context: Context, order: Order | None, said: Said) -> None:
    outlet = await here(context)
    if order is None or order.closed_at is None or order.closed_at < outlet.at - STAYS_OPEN:
        no("not-now", "You can rate a visit for 7 days after paying.")
    is_first = await feedback.give(context, order.id, said, outlet.day)
    # With "orders", every phone at the table stops asking.
    context.changed("customers", "orders")
    if is_first and said.stars < feedback.HAPPY:
        await advice.ask(context)
