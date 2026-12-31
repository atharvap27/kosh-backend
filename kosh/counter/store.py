"""The store in the Back office: how busy each hour is, what the food cost, and changes that the owner can look up later."""

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any, NamedTuple
from uuid import UUID

from sqlalchemy import Row

from kosh import messaging, stock
from kosh.ai import ideas
from kosh.billing import figures
from kosh.billing.figures import Period
from kosh.core import audit
from kosh.core.context import Context
from kosh.core.words import amount_of
from kosh.counter import Here, here
from kosh.counter import day as closing
from kosh.menu import editing
from kosh.stock import buying, recipes, suppliers
from kosh.stock import figures as food
from kosh.stock.forecast import LOOKS_BACK, Kitchen

WAYS = {"cash": "in cash", "till": "with cash from the till", "upi": "with UPI", "bank": "by bank transfer"}


# ---------- the forecast
async def kitchen(context: Context) -> Kitchen:
    place = await here(context)
    period = Period([place.outlet], place.day - timedelta(days=LOOKS_BACK), place.day - timedelta(days=1))
    sales = await figures.by_hour(context, period, place.zone)
    total = sum(sales.values())
    hours = [sales.get(hour, 0) / total if total else 0.0 for hour in range(24)]
    return Kitchen(place.at, place.day, place.zone, place.day_ends, hours, await _less(context, place))


async def _less(context: Context, place: Here) -> dict[UUID, int]:
    """What an approved idea takes off orders that come tomorrow."""
    tomorrow = place.calendar_day + timedelta(days=1)
    return {
        UUID(row.facts["itemId"]): row.facts["less"]
        for row in await ideas.running(context, "buy-less", place.opening_day)
        if row.made["every order"] or row.facts["weekday"] == tomorrow.weekday()
    }


async def running_out(context: Context) -> list[stock.Item]:
    """What has to be ordered now: it runs out within two days, and nothing is on its way."""
    return [item for item in await stock.levels(context, await kitchen(context)) if item.suggested]


# ---------- food cost
async def food_cost(
    context: Context, outlets: Sequence[UUID], first: date, last: date
) -> dict[tuple[UUID, date], tuple[int, int]]:
    """By outlet and day: what the food cost, and what the dishes with a recipe sold for before GST."""
    since = await recipes.written_at(context)
    outlets = [outlet for outlet in outlets if not await recipes.without_price(context, outlet)]
    if not since or not outlets:
        return {}
    sold_for = await figures.sold_since(context, Period(outlets, first, last), since)
    costs = await food.cost_by_day(context, outlets, first, last)
    return {key: (costs.get(key, 0), sold_for.get(key, 0)) for key in sorted({*costs, *sold_for}, key=str)}


def share(days: Mapping[tuple[UUID, date], tuple[int, int]], outlet: UUID) -> float | None:
    """From 0 to 1. None if Kosh cannot know."""
    cost = sum(cost for (own, _), (cost, _) in days.items() if own == outlet)
    sold_for = sum(amount for (own, _), (_, amount) in days.items() if own == outlet)
    return cost / sold_for if sold_for > 0 else None


# ---------- recipes
class Recipe(NamedTuple):
    dish: UUID
    name: str
    price: int
    parts: Sequence[Row[Any]]

    @property
    def cost(self) -> int:
        return recipes.cost_of(self.parts)


async def dishes(context: Context) -> dict[UUID, tuple[str, int]]:
    """The name of each dish on the menu, and the price of one plate of it at this outlet."""
    outlet = context.outlet_id
    found = {}
    for dish_id, dish, _ in await editing.every_dish(context, outlet):
        first = dish.sizes[0] if dish.sizes else dish
        found[dish_id] = dish.name, first.other_prices.get(outlet, first.price)
    return found


async def recipe_book(context: Context) -> list[Recipe]:
    written = await recipes.lines(context)
    return [Recipe(dish, *known, written[dish]) for dish, known in (await dishes(context)).items() if dish in written]


# ---------- changes that the owner can look up later
async def adjust(context: Context, item: UUID, there_is: int, reason: str) -> None:
    change = await stock.adjust(context, item, there_is, reason, (await here(context)).day)
    row = await stock.get(context, item)
    await audit.note(
        context, "stock.adjusted", subject=item, before={"quantity": amount_of(there_is - change, row.unit)},
        after={"item": row.name, "quantity": amount_of(there_is, row.unit), "reason": reason},
    )  # fmt: skip
    context.changed("stock")


async def throw_away(context: Context, item: UUID, quantity: int, reason: str) -> None:
    cost = await stock.throw_away(context, item, quantity, reason, (await here(context)).day)
    row = await stock.get(context, item)
    await audit.note(
        context, "stock.thrown-away", subject=item, amount=cost,
        after={"item": row.name, "quantity": amount_of(quantity, row.unit), "reason": reason},
    )  # fmt: skip
    context.changed("stock")


async def finish_count(context: Context) -> int:
    changed = await stock.finish_count(context, (await here(context)).day)
    await audit.note(context, "stock.counted", after={"changed": changed})
    context.changed("stock")
    return changed


async def save_order(
    context: Context, order: UUID, supplier: UUID, deliver_by: date, wanted: Mapping[UUID, int], *, send: bool
) -> None:
    number = await buying.save(context, order, supplier, deliver_by, wanted, send=send)
    if send:
        [saved] = await buying.orders(context, order)
        details = (await here(context)).details
        lines = [f"{line.name}: {amount_of(line.quantity, line.unit)}" for line in saved.lines]
        text = "\n".join(
            [f"Namaste, order from {details.name}, {details.outlet}.", f"PO {number}", *lines,
             f"Please deliver on {deliver_by:%A}, {deliver_by.day} {deliver_by:%B} by 9 am. Reply OK to confirm."]
        )  # fmt: skip
        await messaging.write_down(context, "purchase-order", order, saved.row.mobile, text)
    context.changed("stock")


async def receive(context: Context, order: UUID, receipt: buying.Receipt) -> None:
    row, supplier, total = await buying.receive(context, order, receipt, (await here(context)).day)
    await audit.note(
        context, "purchase.received", subject=order, amount=total, after={"number": row.number, "supplier": supplier}
    )
    context.changed("stock")


async def pay_supplier(context: Context, supplier: UUID, amount: int, how: suppliers.Way, reference: str) -> None:
    await suppliers.paid(context, supplier, amount, how, (await here(context)).day, reference=reference)
    name = (await suppliers.get(context, supplier)).name
    if how == "till":
        await closing.pay_from_office(context, amount, f"Paid to {name}", reference)
    await audit.note(
        context, "supplier.paid", subject=supplier, amount=amount, after={"supplier": name, "how": WAYS[how]}
    )
    context.changed("stock")
