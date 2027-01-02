"""The figures that show whether an idea worked: the four weeks before the approval beside all days since then."""

from collections.abc import Collection, Mapping
from dataclasses import replace
from datetime import date, timedelta
from typing import Literal, NamedTuple, get_args

from kosh import kitchen, orders, stock
from kosh.billing import figures
from kosh.billing.figures import Period
from kosh.core.context import Context
from kosh.core.words import money
from kosh.counter import Here, store
from kosh.customers import feedback
from kosh.floor import waitlist

type Name = Literal["dish-sales", "sales", "average-bill", "rating", "complaints", "kitchen-minutes", "paying-minutes", "groups-left", "food-cost", "wastage"]  # fmt: skip
NAMES: tuple[str, ...] = get_args(Name.__value__)
# What the owner reads, and whether more of it is good.
LABELS: Mapping[str, tuple[str, bool]] = {
    "dish-sales": ("{dish} sold a week", True), "sales": ("Sales a week", True), "average-bill": ("Average bill", True), "rating": ("Average rating", True),
    "complaints": ("Of 100 ratings, {reason}", False), "kitchen-minutes": ("Minutes from order to food", False),
    "paying-minutes": ("Minutes from asking for the bill until it is paid", False),
    "groups-left": ("Of 100 groups on the waitlist, left without a table", False), "food-cost": ("Food cost, of each ₹100", False), "wastage": ("Food thrown away a week", False),
}  # fmt: skip
REASONS = {
    "waited": "waited long", "cold": "food was cold", "taste": "did not like the taste", "service": "not happy with the service", "dirty": "not clean", "price": "too expensive",
}  # fmt: skip
BEFORE, AT_LEAST = timedelta(days=28), 14
# So many percent count as a change. Less can be chance.
A_CHANGE = 10
# With fewer ratings nobody can tell.
ENOUGH_RATINGS = 5
ENOUGH_GROUPS = 10


class Measured(NamedTuple):
    label: str
    # Null if there is too little to tell.
    before: float | None
    after: float | None
    before_text: str
    after_text: str
    # In percent, and positive if it got better.
    better_by: int | None


async def _value(context: Context, place: Here, goal: Mapping[str, str], first: date, last: date) -> float | None:
    period, weeks = Period([place.outlet], first, last), ((last - first).days + 1) / 7
    match goal["measure"]:
        case "dish-sales":
            sold = sum(row.quantity for row in await figures.dishes(context, period) if row.name == goal["dish"])
            return sold / weeks
        case "sales" | "average-bill":
            row = (await figures.sales(context, period))[place.outlet]
            return row.total / weeks if goal["measure"] == "sales" else row.total / row.bills if row.bills else None
        case "rating" | "complaints":
            rows = await feedback.between(context, first, last)
            if len(rows) < ENOUGH_RATINGS:
                return None
            if goal["measure"] == "rating":
                return float(sum(row.stars for row in rows)) / len(rows)
            return sum(goal["reason"] in row.reasons for row in rows) * 100 / len(rows)
        case "kitchen-minutes":
            if goal.get("dish"):
                dishes = await kitchen.minutes_by_dish(context, first, last)
                return next((float(row.minutes) for row in dishes if row.name == goal["dish"]), None)
            waits = (await kitchen.waits(context, first, last, place.zone, (0, 24))).values()
            tickets = sum(many for many, _ in waits)
            return sum(many * minutes for many, minutes in waits) / tickets if tickets else None
        case "paying-minutes":
            tables = [row for row in await orders.times_at_tables(context, [place.outlet], first, last) if row.asked]
            asked = sum(row.asked for row in tables)
            return sum(row.asked * (row.minutes_to_pay or 0) for row in tables) / asked if asked else None
        case "groups-left":
            groups = await waitlist.between(context, [place.outlet], place.zone, first, last)
            return (
                sum(row.state == "left" for row in groups) * 100 / len(groups) if len(groups) >= ENOUGH_GROUPS else None
            )
        case "food-cost":
            known = store.share(await store.food_cost(context, [place.outlet], first, last), place.outlet)
            return known * 100 if known is not None else None
        case _:
            return sum(row.cost for row in await stock.wasted(context, first) if row.day <= last) / weeks


async def _usual_dish(context: Context, place: Here, first: date, last: date) -> float | None:
    """What the dish in the middle of the menu sold a week."""
    sold = sorted(row.quantity for row in await figures.dishes(context, Period([place.outlet], first, last)))
    return sold[len(sold) // 2] / (((last - first).days + 1) / 7) if sold else None


def _text(measure: str, value: float | None) -> str:
    if value is None:
        return "not known"
    if measure in ("sales", "average-bill", "wastage"):
        return money(round(value / 100) * 100)
    if measure == "rating":
        return f"{value:.1f}"
    return f"₹{value:.0f}" if measure == "food-cost" else f"{value:.0f}"


def label(goal: Mapping[str, str]) -> str:
    text = LABELS[goal["measure"]][0].format(dish=goal.get("dish", ""), reason=REASONS.get(goal.get("reason", ""), ""))
    return f"{text}, {goal['dish']}" if goal["measure"] == "kitchen-minutes" and goal.get("dish") else text


async def measured(context: Context, place: Here, goal: Mapping[str, str], start: date, last: date) -> Measured:
    """`start` is the day of the approval. It counts neither as before nor as after."""
    here = replace(context, outlet=place.outlet)
    name, up_is_good = goal["measure"], LABELS[goal["measure"]][1]
    days = (last - start).days
    if goal.get("new") and days >= AT_LEAST:
        before = await _usual_dish(here, place, start + timedelta(days=1), last)
    else:
        before = await _value(here, place, goal, start - BEFORE, start - timedelta(days=1))
    after = await _value(here, place, goal, start + timedelta(days=1), last) if days >= AT_LEAST else None
    better_by = None
    if before is not None and after is not None and (before or after):
        change = round((after - before) * 100 / before) if before else 100
        better_by = change if up_is_good else -change
    before_text = (
        f"{_text(name, before)} of a usual dish" if goal.get("new") and before is not None else _text(name, before)
    )
    return Measured(label(goal), before, after, before_text, _text(name, after), better_by)


def is_known(measure: str, dish: str, reason: str, menu: Collection[str]) -> bool:
    """Whether a goal can be measured at all."""
    if measure == "complaints":
        return reason in REASONS
    return measure in NAMES and (measure != "dish-sales" or dish in menu)
