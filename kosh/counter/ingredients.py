"""What bills take out of the store."""

from datetime import date
from uuid import UUID, uuid7

from kosh import orders, stock
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import job
from kosh.counter import here
from kosh.stock import Why, recipes


async def sold(context: Context, order: UUID, day: date) -> None:
    """The ingredients leave the store a moment later, so nobody waits for it at the till."""
    if await recipes.any_recipe(context):
        await context.later("stock.use", outlet=str(context.outlet_id), order=str(order), day=str(day))


async def cooked_for_nothing(context: Context, dish: UUID, quantity: int) -> None:
    """A dish that was cancelled after it was cooked. Its food is gone as well."""
    if await recipes.any_recipe(context):
        await context.later(
            "stock.use", outlet=str(context.outlet_id), source=str(uuid7()), dish=str(dish), quantity=str(quantity),
            day=str((await here(context)).day),
        )  # fmt: skip


@job("stock.use")
async def _use(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=UUID(details["outlet"]))
        day = date.fromisoformat(details["day"])
        if "dish" in details:
            dishes = {UUID(details["dish"]): int(details["quantity"])}
            await stock.use(context, dishes, Why("cancelled", day, source=UUID(details["source"])))
        else:
            dishes = {}
            for order in await orders.find(context, [UUID(details["order"])]):
                for line in order.lines:
                    dishes[line.dish_id] = dishes.get(line.dish_id, 0) + line.quantity
                await stock.use(context, dishes, Why("use", day, source=order.id))
        context.changed("stock")
    await context.after_saving()
