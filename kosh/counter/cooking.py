"""What the kitchen marks shows on the bills, and what captains carry out shows in the kitchen's list."""

from collections.abc import Sequence
from uuid import UUID

from kosh import kitchen, menu, orders
from kosh.core.context import Context
from kosh.counter import Here
from kosh.counter.bills import COOKS_FOR
from kosh.kitchen import Marked


async def mark(context: Context, lines: Sequence[tuple[int, UUID]], *, ready: bool) -> None:
    # The orders first, as everywhere else, so that nobody waits for each other in a circle.
    open_orders = await orders.lock_open(context, await kitchen.orders_of(context, [number for number, _ in lines]))
    await _show_on_bills(context, open_orders, await kitchen.mark(context, lines, context.at, ready=ready), ready=ready)


async def reopen(context: Context, number: int) -> None:
    open_orders = await orders.lock_open(context, await kitchen.orders_of(context, [number]))
    await _show_on_bills(context, open_orders, await kitchen.reopen(context, number, context.at), ready=False)


async def _show_on_bills(
    context: Context, open_orders: list[orders.Order], marked: list[Marked], *, ready: bool
) -> None:
    for order in open_orders:
        waiting = await kitchen.still_waiting(context, order.id)
        for each in marked:
            if order.id in each.orders:
                orders.follow_kitchen(
                    order, each.dishes, waiting, ready=ready, now=context.at, expected=context.at + COOKS_FOR
                )
        await orders.save(context, order)
    context.changed("kitchen", "bills")


async def carry_out(context: Context, lines: Sequence[tuple[UUID, UUID]], *, served: bool) -> None:
    """Ready dishes reached the table, or they did not after all."""
    before, after = ("ready", "served") if served else ("served", "ready")
    wanted = set(lines)
    for order in await orders.lock_open(context, sorted({order_id for order_id, _ in lines})):
        for line in order.lines:
            if (order.id, line.id) in wanted and line.kitchen == before:
                line.kitchen = after  # type: ignore[assignment]
                line.served_by = context.person if served else None
        await orders.save(context, order)
    context.changed("bills")


async def hint(context: Context, order_id: UUID, outlet: Here) -> str | None:
    """Something worth knowing before sending an order, or None."""
    found = await orders.find(context, [order_id])
    if not found:
        return None
    breads = {
        row.id
        for row in await menu.sold_now(context, outlet.outlet, outlet.zone, with_gst=False)
        if row.category == "Breads"
    }
    mine = [line for line in found[0].lines if line.dish_id in breads]
    ordered = [line for line in mine if line.is_sent]
    if not ordered or len(ordered) == len(mine):
        return None
    bread = "naan" if all(line.name.endswith("Naan") for line in ordered) else "bread"
    guests, quantity = found[0].guests, sum(line.quantity for line in ordered)
    return (
        f"{guests} guest{'' if guests == 1 else 's'}, {quantity} {bread} already ordered. Did the table ask for more?"
    )
