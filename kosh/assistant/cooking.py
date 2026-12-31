"""Kosh thinks of what goes into each dish, so that the stock works from the first bill. The owner checks every recipe."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

import structlog
from pydantic import BaseModel, Field

from kosh import ai
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import job
from kosh.counter import here
from kosh.menu import editing
from kosh.menu.importing import EGG, MEAT
from kosh.stock import recipes, suggested
from kosh.stock.suggested import Ingredient, Suggested

AT_ONCE = 20
# So many of the owner's own recipes show Kosh how big a plate is here.
EXAMPLES = 20
SMALL = {"kg": "g", "litre": "ml", "pieces": "pieces"}
TIMES = {"kg": 1, "litre": 1, "pieces": 1000}
# More than this on one plate is a mistake.
MOST = {"kg": 1500, "litre": 1000, "pieces": 24_000}
MOST_PARTS, LONGEST_NOTE = 12, 200
log = structlog.get_logger("kosh")


@dataclass(frozen=True)
class Dish:
    id: UUID
    name: str
    food: str
    facts: dict[str, Any]


@dataclass(frozen=True)
class Work:
    dishes: dict[str, Dish]
    # The name and unit of everything in the stock, by its name in small letters.
    items: dict[str, tuple[str, str]]
    data: dict[str, Any]


async def without_recipe(context: Context) -> list[Dish]:
    """Dishes that nobody thought of yet, in menu order."""
    known = {*await recipes.written_at(context), *await suggested.thought_of(context)}
    return [
        Dish(
            dish_id, dish.name, dish.food,
            {
                "name": dish.name, "category": dish.category, "food": dish.food,
                "price in rupees": (dish.sizes[0].price if dish.sizes else dish.price) / 100,
                **({"one plate is the size": dish.sizes[0].name} if dish.sizes else {}),
            },
        )
        for dish_id, dish, _ in await editing.every_dish(context, context.outlet_id)
        if dish_id not in known
    ]  # fmt: skip


async def prepare(context: Context) -> Work:
    chosen = {f"D{number}": dish for number, dish in enumerate((await without_recipe(context))[:AT_ONCE], 1)}
    items = await recipes.items(context)
    names = {dish_id: dish.name for dish_id, dish, _ in await editing.every_dish(context, context.outlet_id)}
    written = {names[dish]: parts for dish, parts in (await recipes.lines(context)).items() if dish in names}
    data = {
        "restaurant": (await here(context)).details.name,
        "in the stock already": [{"name": item.name, "unit": item.unit} for item in items],
        "recipes that the owner checked": {
            name: [f"{part.name}: {part.quantity // TIMES[part.unit]} {SMALL[part.unit]}" for part in parts if part.item_id]
            for name, parts in list(written.items())[-EXAMPLES:]
        },
        "dishes": {key: dish.facts for key, dish in chosen.items()},
    }  # fmt: skip
    return Work(chosen, {item.name.lower(): (item.name, item.unit) for item in items}, data)


# ---------- Gemini
class Part(BaseModel):
    name: str = Field(description="The ingredient as a restaurant buys it, such as Paneer or Tomatoes")
    unit: Literal["kg", "litre", "pieces"] = Field(description="How the store counts it")
    amount: float = Field(description="For one plate: grams if the unit is kg, millilitres if litre, else pieces")
    kind: Literal["Vegetables", "Dairy", "Meat", "Dry goods", "Drinks", "Other"]


class Recipe(BaseModel):
    dish: str = Field(description="The key of the dish, such as D1")
    parts: list[Part]
    note: str = Field(description="What the owner has to check here, in one short sentence, or empty")


class Recipes(BaseModel):
    recipes: list[Recipe]


WRITE = ai.Task(
    name="stock.recipes",
    instructions="""You are an experienced chef in India who sets up the store of a restaurant. For every dish, write what one plate takes out \
of the store, so that the stock goes down with each bill.
- Think about each dish: how it is cooked in Indian restaurants, which gravy, and how big a plate is at this price. The owner's own recipes \
show how big plates are here: follow them.
- Raw weight as it leaves the store, with bone and peel, not the cooked weight.
- Write what costs money or runs out: meat, paneer, vegetables, flour, rice, dal, dairy, butter, nuts, bottles. Break gravies and doughs down \
into what the restaurant buys. Leave out water, salt, spices, herbs for the top and cooking oil for the pan; oil for deep frying counts.
- What is bought ready is one part: a bottle of water is 1 piece of "Mineral water 1 litre", not water.
- Use the same name for the same thing in every dish. If it is in the stock already, copy its name and unit from there.
- Every part is one thing: write Potato, Carrot and Green peas, never "Mixed vegetables".
- Between 1 and 8 parts, the most important first.
- A dish marked veg has no meat, fish or egg.
- Write a note only if the owner has to check something special, such as a combo whose dishes nobody named, or a size that is not clear. \
Do not write notes that fit every dish. If you cannot know what a dish is, give it no parts and say so in the note.""",
    answer=Recipes,
    thinking="low",
    seconds=90,
)


def _parts(recipe: Recipe, dish: Dish, items: dict[str, tuple[str, str]]) -> tuple[list[Ingredient], list[str]]:
    """What goes in, and what is wrong with it."""
    parts, wrong = dict[str, Ingredient](), list[str]()
    for part in recipe.parts:
        name, unit = items.get(part.name.strip().lower(), (part.name.strip(), part.unit))
        quantity = round(part.amount * TIMES[part.unit])
        rules = {
            "is counted in " + unit: unit == part.unit,
            "has a bad name": 0 < len(name) <= 60,
            "cannot be the amount for one plate": 0 < quantity <= MOST[part.unit],
            "is there twice": name.lower() not in parts,
            "is not veg": dish.food == "non-veg" or (not MEAT.search(name) and (dish.food == "egg" or not EGG.search(name))),
        }  # fmt: skip
        wrong += [f"{name} {rule}" for rule, is_kept in rules.items() if not is_kept]
        parts[name.lower()] = Ingredient(name, unit, part.kind, quantity)
    if len(parts) > MOST_PARTS:
        wrong.append("too many parts")
    return list(parts.values()), wrong


def checked(answer: Recipes, work: Work) -> tuple[list[Suggested], dict[str, list[str]]]:
    """What the owner may see, and what is wrong with the others."""
    good, mistakes = dict[str, Suggested](), dict[str, list[str]]()
    # A new thing has one unit in all recipes of an answer: the first one.
    items = dict(work.items)
    for recipe in answer.recipes:
        dish = work.dishes.get(recipe.dish)
        if dish is None or recipe.dish in good:
            continue
        parts, wrong = _parts(recipe, dish, items)
        if wrong:
            log.info("recipe left out", dish=dish.name, wrong=wrong)
            mistakes[recipe.dish] = wrong
            continue
        items |= {part.name.lower(): (part.name, part.unit) for part in parts if part.name.lower() not in items}
        good[recipe.dish] = Suggested(dish.id, parts, recipe.note.strip()[:LONGEST_NOTE])
    left_out = {key: mistakes.get(key, ["this dish was missing"]) for key in work.dishes if key not in good}
    return list(good.values()), left_out


async def compose(database: Database, restaurant: UUID, work: Work) -> list[Suggested]:
    good, mistakes = checked(await ai.ask(database, restaurant, WRITE, work.data), work)
    if mistakes:
        # Once more, only for those, with what was wrong.
        data = work.data | {"dishes": {key: work.data["dishes"][key] for key in mistakes}, "mistakes in your last answer": mistakes}  # fmt: skip
        again = Work({key: work.dishes[key] for key in mistakes}, _with_new(work.items, good), data)
        try:
            better, _ = checked(await ai.ask(database, restaurant, WRITE, data), again)
        except ai.NoAnswer:
            better = []
        good += better
    # A dish without a good recipe is not tried again and again. The owner can write it.
    done = {each.dish for each in good}
    return good + [Suggested(dish.id, [], "") for dish in work.dishes.values() if dish.id not in done]


def _with_new(items: dict[str, tuple[str, str]], found: Sequence[Suggested]) -> dict[str, tuple[str, str]]:
    return {part.name.lower(): (part.name, part.unit) for each in found for part in each.parts} | items


# ---------- the work
async def ask(context: Context) -> bool:
    """False if there is nothing to do. For a menu that was just read, and for dishes that came later."""
    if not ai.is_connected() or not await without_recipe(context) or not await suggested.start(context):
        return False
    context.changed("stock")
    await context.later("stock.write-recipes", outlet=str(context.outlet_id))
    return True


@job("stock.write-recipes")
async def write(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    """Some dishes at a time, so that the first recipes are there soon."""
    if restaurant is None:
        return
    outlet = UUID(details["outlet"])
    async with database.transaction(restaurant) as tx:
        work = await prepare(Context(tx, restaurant=restaurant, outlet=outlet))
    written, problem = list[Suggested](), None
    if work.dishes:
        try:
            written = await compose(database, restaurant, work)
        except ai.NoAnswer as error:
            problem = error.detail
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        await suggested.add(context, written)
        if written and await without_recipe(context):
            await suggested.goes_on(context)
            await context.later("stock.write-recipes", outlet=details["outlet"])
        else:
            await suggested.end(context, problem)
        context.changed("stock")
    await context.after_saving()
