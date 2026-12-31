"""How the restaurant runs, for the second half of the first page: what it takes, what changed, and what to expect."""

from collections import Counter
from dataclasses import replace
from datetime import timedelta
from typing import NamedTuple

from kosh import kitchen, orders
from kosh.billing import figures
from kosh.billing.figures import Period
from kosh.core.context import Context
from kosh.counter import Here, store
from kosh.customers import feedback

WEEKS = 4
# A dish has to sell so many before a change says something.
A_FEW, MOST_CHANGES = 5, 8
# In percent.
A_CHANGE = 20


async def expected_today(context: Context, place: Here) -> int | None:
    """The same weekday in the last four weeks, moved by how this week compares with the weeks before."""
    today, outlets = place.opening_day, [place.outlet]
    by_day = {
        row.day: row.total
        for row in await figures.by_day(context, Period(outlets, today - timedelta(days=28), today - timedelta(days=1)))
    }
    same = [by_day[day] for week in range(1, WEEKS + 1) if (day := today - timedelta(days=7 * week)) in by_day]
    if len(same) < 2:
        return None
    week = sum(by_day.get(today - timedelta(days=back), 0) for back in range(1, 8))
    earlier = sum(by_day.get(today - timedelta(days=back), 0) for back in range(8, 29)) / 3
    # One odd week must not double the guess.
    trend = min(1.2, max(0.8, week / earlier)) if earlier else 1
    return max(0, round(sum(same) / len(same) * trend))


class Runs(NamedTuple):
    food_cost: float | None
    rating: float | None
    ratings: int
    kitchen_minutes: float | None
    paying_minutes: float | None


async def runs(context: Context, place: Here, period: Period) -> Runs:
    context, first, last = replace(context, outlet=place.outlet), period.first, period.last
    stars = [row.stars for row in await feedback.between(context, first, last)]
    waits = (await kitchen.waits(context, first, last, place.zone, (0, 24))).values()
    tickets = sum(many for many, _ in waits)
    tables = await orders.times_at_tables(context, [place.outlet], first, last)
    asked = sum(row.asked for row in tables)
    return Runs(
        store.share(await store.food_cost(context, [place.outlet], first, last), place.outlet),
        sum(stars) / len(stars) if stars else None, len(stars),
        sum(many * minutes for many, minutes in waits) / tickets if tickets else None,
        sum(row.asked * (row.minutes_to_pay or 0) for row in tables) / asked if asked else None,
    )  # fmt: skip


async def changes(context: Context, now: Period, before: Period) -> list[tuple[str, int, int]]:
    """Dishes with how many were sold now and before, the biggest change in plates first."""
    sold = Counter({row.name: row.quantity for row in await figures.dishes(context, now)})
    sold_before = Counter({row.name: row.quantity for row in await figures.dishes(context, before)})
    found = [
        (name, sold[name], sold_before[name])
        for name in {*sold, *sold_before}
        if max(sold[name], sold_before[name]) >= A_FEW
        and abs(sold[name] - sold_before[name]) * 100 >= A_CHANGE * max(1, sold_before[name])
    ]
    return sorted(found, key=lambda each: (-abs(each[1] - each[2]), each[0]))[:MOST_CHANGES]
