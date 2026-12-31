"""What goes into one plate of a dish. The same in every outlet; what it costs depends on what each outlet pays."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found
from kosh.stock import worth


@dataclass(frozen=True)
class Part:
    """An item of the stock and how much of it, or only a cost for spices and oil."""

    item: UUID | None
    quantity: int
    cost: int


async def any_recipe(context: Context) -> bool:
    return bool(await context.tx.value("select exists (select from stock.recipes)"))


# The price here, or else what another outlet pays.
_PRICE = (
    "coalesce((select o.price from stock.outlet_items o where o.item_id = i.id"
    " order by o.price > 0 desc, o.outlet_id = :outlet desc limit 1), 0)"
)


async def lines(context: Context, dish: UUID | None = None) -> dict[UUID, list[Row[Any]]]:
    """By dish: `item_id`, `name`, `unit`, `quantity`, `price` and `cost` of each part."""
    rows = await context.tx.all(
        f"select r.dish_id, r.item_id, coalesce(i.name, '') as name, coalesce(i.unit, 'kg') as unit, r.quantity, r.cost, {_PRICE} as price,"  # noqa: S608
        " coalesce((select o.price - o.price_before from stock.outlet_items o where o.item_id = i.id and o.outlet_id = :outlet), 0) as dearer"
        " from stock.recipe_lines r left join stock.items i on i.id = r.item_id"
        " where cast(:dish as uuid) is null or r.dish_id = :dish order by r.dish_id, r.position",
        outlet=context.outlet_id, dish=dish,
    )  # fmt: skip
    found: dict[UUID, list[Row[Any]]] = {}
    for row in rows:
        found.setdefault(row.dish_id, []).append(row)
    return found


def cost_of(parts: Sequence[Row[Any]]) -> int:
    return sum(part.cost if part.item_id is None else worth(part.price, part.quantity) for part in parts)


async def items(context: Context) -> Sequence[Row[Any]]:
    return await context.tx.all(
        f"select i.id, i.name, i.unit, {_PRICE} as price from stock.items i order by i.name",  # noqa: S608
        outlet=context.outlet_id,
    )


async def save(context: Context, dish: UUID, parts: Sequence[Part]) -> None:
    known = {row.id for row in await items(context)}
    if any(part.item and part.item not in known for part in parts):
        raise not_found("One of the ingredients")
    await context.tx.run(
        "insert into stock.recipes (dish_id, restaurant_id) values (:dish, :restaurant) on conflict do nothing",
        dish=dish, restaurant=context.restaurant_id,
    )  # fmt: skip
    await context.tx.run("delete from stock.recipe_lines where dish_id = :dish", dish=dish)
    await context.tx.run_each(
        "insert into stock.recipe_lines (restaurant_id, dish_id, position, item_id, quantity, cost)"
        " values (:restaurant, :dish, :position, :item, :quantity, :cost)",
        [
            {"restaurant": context.restaurant_id, "dish": dish, "position": position, "item": part.item, "quantity": part.quantity, "cost": part.cost}
            for position, part in enumerate(parts, 1)
        ],
    )  # fmt: skip


async def remove(context: Context, dish: UUID) -> None:
    await context.tx.run("delete from stock.recipes where dish_id = :dish", dish=dish)


async def without_price(context: Context, outlet: UUID) -> Sequence[Row[Any]]:
    """Ingredients whose price nobody wrote down here. Until then nobody knows what the food costs."""
    return await context.tx.all(
        "select i.id, i.name, i.unit, greatest(o.quantity, 0) as quantity from stock.outlet_items o join stock.items i on i.id = o.item_id"
        " where o.outlet_id = :outlet and o.price = 0 and exists (select from stock.recipe_lines where item_id = i.id) order by i.name",
        outlet=outlet,
    )  # fmt: skip


async def written_at(context: Context) -> dict[UUID, datetime]:
    """Since when Kosh knows what each of these dishes costs."""
    return {
        row.dish_id: row.created_at for row in await context.tx.all("select dish_id, created_at from stock.recipes")
    }
