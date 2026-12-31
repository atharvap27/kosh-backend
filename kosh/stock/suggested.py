"""Recipes that Kosh suggests. Nothing comes out of stock before the owner says yes to them."""

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.stock import recipes

# A job that broke off never says so.
GIVEN_UP_MINUTES = 5
PLACES = {"Vegetables": "Cold room", "Dairy": "Cold room", "Meat": "Freezer", "Drinks": "Bar"}
DRY_STORE = "Dry store"


@dataclass(frozen=True)
class Ingredient:
    name: str
    unit: str
    kind: str
    # Thousandths of the unit, for one plate.
    quantity: int


@dataclass(frozen=True)
class Suggested:
    dish: UUID
    parts: Sequence[Ingredient]
    note: str


# ---------- whether Kosh is writing
async def start(context: Context) -> bool:
    """False if it is writing already."""
    return bool(
        await context.tx.run(
            "insert into stock.recipe_runs (restaurant_id) values (:restaurant)"
            " on conflict (restaurant_id) do update set started_at = now(), ended_at = null, problem = null"
            " where recipe_runs.ended_at is not null or recipe_runs.started_at < now() - make_interval(mins => :minutes)",
            restaurant=context.restaurant_id,
            minutes=GIVEN_UP_MINUTES,
        )
    )


async def goes_on(context: Context) -> None:
    """A long menu takes many answers. Each one shows that Kosh is still at it."""
    await context.tx.run("update stock.recipe_runs set started_at = now()")


async def end(context: Context, problem: str | None) -> None:
    await context.tx.run("update stock.recipe_runs set ended_at = now(), problem = :problem", problem=problem)


async def last_run(context: Context) -> Row[Any] | None:
    """`is_running`, and the `problem` of the last time."""
    return await context.tx.one(
        "select ended_at is null and started_at > now() - make_interval(mins => :minutes) as is_running, problem from stock.recipe_runs",
        minutes=GIVEN_UP_MINUTES,
    )


# ---------- what it suggested
async def add(context: Context, found: Sequence[Suggested]) -> None:
    await context.tx.run_each(
        "insert into stock.suggested_recipes (dish_id, restaurant_id, parts, note) values (:dish, :restaurant, cast(:parts as jsonb), :note)"
        " on conflict (dish_id) do nothing",
        [
            {
                "dish": each.dish, "restaurant": context.restaurant_id, "note": each.note,
                "parts": json.dumps([asdict(part) for part in each.parts], ensure_ascii=False),
            }
            for each in found
        ],
    )  # fmt: skip


async def thought_of(context: Context) -> set[UUID]:
    """Dishes that Kosh does not have to think of again, also because the owner said no."""
    return {row.dish_id for row in await context.tx.all("select dish_id from stock.suggested_recipes")}


async def waiting(context: Context) -> dict[UUID, Suggested]:
    rows = await context.tx.all(
        "select dish_id, parts, note from stock.suggested_recipes s where state = 'waiting'"
        " and not exists (select from stock.recipes r where r.dish_id = s.dish_id)"
    )
    return {row.dish_id: Suggested(row.dish_id, [Ingredient(**part) for part in row.parts], row.note) for row in rows}


async def _decide(context: Context, dishes: Sequence[UUID], state: str) -> int:
    return await context.tx.run(
        "update stock.suggested_recipes set state = :state, decided_at = now(), decided_by = :person"
        " where dish_id = any(:dishes) and state = 'waiting'",
        state=state, person=context.person, dishes=list(dishes),
    )  # fmt: skip


async def refuse(context: Context, dish: UUID) -> None:
    if not await _decide(context, [dish], "refused"):
        raise not_found("This recipe")


async def accept(context: Context, wanted: dict[UUID, dict[str, int]]) -> None:
    """The recipes, with the quantities that the owner agreed to, by the name of the ingredient."""
    there = await waiting(context)
    if any(dish not in there for dish in wanted):
        raise refused("Somebody looked at these recipes already. Look again.")
    chosen: dict[UUID, list[Ingredient]] = {}
    for dish, quantities in wanted.items():
        chosen[dish] = [part for part in there[dish].parts if quantities.get(part.name)]
        if len(chosen[dish]) != len(quantities):
            raise refused("One of the ingredients is not in this recipe.")
    items = await _items_for(context, [part for parts in chosen.values() for part in parts])
    for dish, parts in chosen.items():
        # Two names can mean the same item by now.
        used: dict[UUID, int] = {}
        for part in parts:
            item = items[part.name.lower()]
            used[item] = used.get(item, 0) + wanted[dish][part.name]
        await recipes.save(context, dish, [recipes.Part(item, quantity, 0) for item, quantity in used.items()])
    await _decide(context, list(wanted), "accepted")


async def _items_for(context: Context, parts: Sequence[Ingredient]) -> dict[str, UUID]:
    """The items of the stock with these names. New ones have no price and nothing in the store until the owner says so."""
    known = {row.name.lower(): row for row in await recipes.items(context)}
    found: dict[str, UUID] = {}
    for part in parts:
        name = part.name.lower()
        if name in found:
            continue
        if name in known:
            if known[name].unit != part.unit:
                raise refused(
                    f"{known[name].name} is counted in {known[name].unit} by now. Write this recipe yourself."
                )
            found[name] = known[name].id
            continue
        found[name] = uuid7()
        await context.tx.run(
            "insert into stock.items (id, restaurant_id, name, unit, kind) values (:id, :restaurant, :name, :unit, :kind)",
            id=found[name], restaurant=context.restaurant_id, name=part.name, unit=part.unit, kind=part.kind,
        )  # fmt: skip
    # The recipe is the same in every outlet, so each of them keeps the item.
    await context.tx.run(
        "insert into stock.outlet_items (restaurant_id, outlet_id, item_id, place, price, price_before)"
        " select :restaurant, o.id, i.id, coalesce(cast(:places as jsonb) ->> i.kind, :other), 0, 0"
        " from restaurants.outlets o cross join stock.items i where o.archived_at is null and i.id = any(:items)"
        " on conflict do nothing",
        restaurant=context.restaurant_id, places=json.dumps(PLACES), other=DRY_STORE, items=list(found.values()),
    )  # fmt: skip
    return found
