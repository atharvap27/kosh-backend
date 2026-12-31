"""What an approval starts for the ideas that Kosh thought of itself, and how it is put back."""

from collections import defaultdict
from datetime import date
from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh import kitchen, menu, restaurants
from kosh.core.context import Context
from kosh.core.problems import refused
from kosh.menu import editing
from kosh.menu.editing import Dish, Price
from kosh.stock import recipes
from kosh.stock.recipes import Part

LONGEST_NOTE, LONGEST_DESCRIPTION = 200, 300


async def start(context: Context, row: Row[Any], message: str, price: int | None, until: date, *, extra: bool) -> dict[str, object]:  # fmt: skip
    """`context` is at the outlet of the idea. Returns what is needed to put it back."""
    facts = row.facts
    match row.kind:
        case "kitchen-note":
            return {"note": str(await kitchen.add_note(context, message[:LONGEST_NOTE], [dish["name"] for dish in facts["dishes"]], until))}  # fmt: skip
        case "new-dish":
            return {"dish": str(await _add(context, facts["newDish"], message, price))}
        case "change-price":
            dish_id, dish = await _dish(context, facts["dishes"][0])
            return await _set_price(context, dish_id, dish, price)
        case "change-dish":
            dish_id, dish = await _dish(context, facts["dishes"][0])
            text = message[:LONGEST_DESCRIPTION]
            made = await _set_price(context, dish_id, dish, price)
            if text != dish.description:
                _, now = await _dish(context, facts["dishes"][0])
                await editing.save_dish(context, dish_id, now._replace(description=text))
                made |= {"changed": str(dish_id), "description": text, "description before": dish.description}
            if extra:
                note = f"{dish.name} is now: {text}"[:LONGEST_NOTE]
                made["note"] = str(await kitchen.add_note(context, note, [dish.name], until))
            context.changed("menu", "setup")
            return made
        case _:
            return {}


async def stop(context: Context, made: dict[str, Any]) -> None:
    """Puts back only what nobody changed since then."""
    if "note" in made:
        await kitchen.end_note(context, UUID(made["note"]))
    if "dish" in made:
        await menu.remove_dish(context, UUID(made["dish"]))
    if "priced" in made or "changed" in made:
        dishes = {own: dish for own, dish, _ in await editing.every_dish(context, context.outlet_id)}
        priced = dishes.get(UUID(made["priced"])) if "priced" in made else None
        if priced and priced.price_at(context.outlet_id) == made["price"]:
            await _save_price(context, UUID(made["priced"]), priced, made["price before"])
        changed = dishes.get(UUID(made["changed"])) if "changed" in made else None
        if changed and changed.description == made["description"]:
            own = UUID(made["changed"])
            now = next(dish for each, dish, _ in await editing.every_dish(context, context.outlet_id) if each == own)
            await editing.save_dish(context, own, now._replace(description=made["description before"]))
    context.changed("menu", "setup")


async def _dish(context: Context, wanted: dict[str, Any]) -> tuple[UUID, Dish]:
    for own, dish, _ in await editing.every_dish(context, context.outlet_id):
        if str(own) == wanted["id"]:
            return own, dish
    raise refused(f"{wanted['name']} is not on the menu any more.")


async def _set_price(context: Context, dish_id: UUID, dish: Dish, price: int | None) -> dict[str, object]:
    before = dish.price_at(context.outlet_id)
    if price is None or price == before:
        return {}
    await _save_price(context, dish_id, dish, price)
    context.changed("menu", "setup")
    return {"priced": str(dish_id), "price": price, "price before": before}


async def _save_price(context: Context, dish_id: UUID, dish: Dish, price: int) -> None:
    """Only here. The price of the first outlet is the usual one, so the others are written down as they are."""
    prices = [
        Price(dish_id, outlet, price if outlet == context.outlet_id else dish.price_at(outlet))
        for outlet, _ in await restaurants.outlets(context)
    ]
    await editing.save_prices(context, prices, {})


async def _add(context: Context, new: dict[str, Any], description: str, price: int | None) -> UUID:
    """A dish that is made of others is cooked where they are, taxed like them, and takes the same out of the stock."""
    every = {own: dish for own, dish, _ in await editing.every_dish(context, context.outlet_id)}
    if any(dish.name.lower() == new["name"].lower() for dish in every.values()):
        raise refused(f"{new['name']} is on the menu already.")
    parts = [every[UUID(each)] for each in new["madeOf"] if UUID(each) in every]
    like = parts[0] if parts else next(iter(every.values()))
    own = uuid7()
    await menu.add_dish(
        context, own, name=new["name"], category=new["category"], price=price or new["price"], food=new["food"], gst=like.gst, station=like.station,
    )  # fmt: skip
    added = next(dish for each, dish, _ in await editing.every_dish(context, context.outlet_id) if each == own)
    elsewhere = [outlet for outlet, _ in await restaurants.outlets(context) if outlet != context.outlet_id]
    await editing.save_dish(context, own, added._replace(description=description[:LONGEST_DESCRIPTION], not_at=elsewhere))  # fmt: skip
    await _add_recipe(context, own, [UUID(each) for each in new["madeOf"]])
    context.changed("menu", "setup")
    return own


async def _add_recipe(context: Context, dish: UUID, made_of: list[UUID]) -> None:
    """Only if every dish in it has a recipe. Half a recipe would make its food cost look too low."""
    known = await recipes.lines(context)
    if not made_of or any(not known.get(each) for each in made_of):
        return
    items: defaultdict[UUID, int] = defaultdict(int)
    other = 0
    for each in made_of:
        for line in known[each]:
            if line.item_id is None:
                other += line.cost
            else:
                items[line.item_id] += line.quantity
    await recipes.save(context, dish, [*(Part(item, many, 0) for item, many in items.items()), *([Part(None, 0, other)] if other else [])])  # fmt: skip
