"""Look-ups about how it feels to be a guest here: what guests say, how long they wait, and what is on the menu for them."""

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Row

from kosh import kitchen, orders
from kosh.assistant.privacy import hide_customers
from kosh.assistant.queries import Asking, Found, bars, many, table
from kosh.billing import figures
from kosh.billing.figures import Period
from kosh.core.words import money
from kosh.customers import feedback
from kosh.floor import waitlist
from kosh.menu import editing
from kosh.stock import recipes

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
REASONS = {
    "waited": "waited long", "cold": "food was cold", "taste": "did not like the taste", "service": "service", "dirty": "not clean", "price": "too expensive",
}  # fmt: skip
MOST_WORDS = 40
# How many weeks the menu and pairs look back.
WEEKS = 4
MOST_DISHES, MOST_PAIRS, SLOWEST = 150, 25, 12
EVENING_FROM = 17
SIZES = ["1 or 2 people", "3 or 4 people", "5 or more people"]
MOST_SIZES = 20


def _dish_list(names: list[str]) -> str:
    return ", ".join(names[:5]) or "nothing"


async def guests_say(asking: Asking) -> Found:
    """Stars, what went wrong with which dishes, and the words of guests. Names of customers stay here."""
    context, days, zone = asking.context, asking.days, ZoneInfo(asking.place.zone)
    rows = await feedback.between(context, days.first, days.last)
    before = await feedback.between(context, days.first_before, days.last_before)
    sources, link = [("Ratings", days.text)], ("See what guests say", "/customers/feedback")
    if not rows:
        return Found("what guests say", {**asking.about, "result": "nobody rated a visit on these days"}, f"Nobody rated a visit, {days.text}.", sources=sources, link=link)  # fmt: skip

    def average(of: object) -> str:
        stars = [row.stars for row in of]  # type: ignore[attr-defined]
        return f"{sum(stars) / len(stars):.1f}" if stars else "nobody rated"

    reasons = Counter(reason for row in rows for reason in row.reasons)
    earlier = Counter(reason for row in before for reason in row.reasons)
    complaints = []
    for reason, count in reasons.most_common():
        dishes = Counter(dish for row in rows if reason in row.reasons for dish in row.dishes)
        on = Counter(f"{row.business_day:%A}" for row in rows if reason in row.reasons)
        complaints.append({
            "what": REASONS[reason], "guests": count, "guests before": earlier[reason], "dishes on their bills": [f"{dish}: {times}" for dish, times in dishes.most_common(5)],
            "days": [f"{day}: {times}" for day, times in on.most_common(3)],
        })  # fmt: skip
    guests = [(customer.id, customer.name) for customer in await asking.everyone() if customer.name]
    menu = [dish.name for _, dish, _ in await editing.every_dish(context, context.outlet_id)]
    words = []
    for row in [row for row in rows if row.words][:MOST_WORDS]:
        time = "evening" if row.at.astimezone(zone).hour >= EVENING_FROM else "daytime"
        said = hide_customers(row.words, guests, menu, asking.hidden)
        words.append(f"{row.stars} of 5 stars, {row.business_day:%A} {time}, had {_dish_list(row.dishes)}: “{said}”")
    facts: dict[str, object] = {
        **asking.about, "ratings": f"{len(rows):,}", "average stars": average(rows), "with fewer than 4 stars": f"{sum(row.stars < feedback.HAPPY for row in rows):,}",
        "what went wrong": complaints or "nothing", "what guests wrote, the newest first": words or "nobody wrote anything",
        "compared with": {"days": days.text_before, "ratings": f"{len(before):,}", "average stars": average(before)},
    }  # fmt: skip
    most = f" Most often: {REASONS[reasons.most_common(1)[0][0]]}." if reasons else ""
    return Found(
        "what guests say", facts, f"**{average(rows)} of 5 stars** from {many(len(rows), 'guest')}, {days.text}.{most}",
        [table(["What went wrong", ">Guests"], [[REASONS[reason], str(count)] for reason, count in reasons.most_common()])] if reasons else [],
        [f"Read every rating of {days.text}."], sources, "Sure about what guests said. Most guests do not rate.", link,
    )  # fmt: skip


async def waiting(asking: Asking) -> Found:
    """The kitchen, each dish, the time at a table, and the time from asking for the bill until it is paid."""
    context, days = asking.context, asking.days
    waits = await kitchen.waits(context, days.first, days.last, asking.place.zone, (0, 24))
    before = await kitchen.waits(context, days.first_before, days.last_before, asking.place.zone, (0, 24))
    tables = await orders.times_at_tables(context, list(asking.outlets), days.first, days.last)
    if not waits and not tables:
        return Found("waiting", {**asking.about, "result": "no table was served on these days"}, f"No table was served, {days.text}.", sources=[("Kitchen tickets", days.text)])  # fmt: skip

    def average(of: Mapping[date, tuple[int, int]]) -> int | None:
        tickets = sum(each for each, _ in of.values())
        return round(sum(each * minutes for each, minutes in of.values()) / tickets) if tickets else None

    by_weekday = [
        (WEEKDAYS[number], average({day: wait for day, wait in waits.items() if day.weekday() == number}))
        for number in range(7)
    ]
    known = [(name, minutes) for name, minutes in by_weekday if minutes is not None]
    slow = [row for row in await kitchen.minutes_by_dish(context, days.first, days.last) if row.times > 1][:SLOWEST]
    asked = sum(row.asked for row in tables)
    to_pay = round(sum(row.asked * (row.minutes_to_pay or 0) for row in tables) / asked) if asked else None
    now, then = average(waits), average(before)
    facts: dict[str, object] = {
        **asking.about, "minutes from order to food": now if now is not None else "not known", "minutes before that": then if then is not None else "not known",
        "minutes from order to food, by weekday": [f"{name}: {minutes}" for name, minutes in known],
        "slowest dishes": [f"{row.name}: {row.minutes} minutes, {row.times} times" for row in slow],
        "minutes guests sit at a table": [f"{WEEKDAYS[row.weekday]}: {row.minutes} minutes, {many(row.tables, 'table')}" for row in tables],
        "minutes from asking for the bill until it is paid": to_pay if to_pay is not None else "not known, because nobody asked for a bill in Kosh",
    }  # fmt: skip
    plain = f"Food takes **{now} minutes** from order to ready, {days.text}." if now is not None else f"Kosh does not know how long food takes, {days.text}."  # fmt: skip
    return Found(
        "waiting", facts, plain, [bars("Minutes from order to food", known, "number")] if known else [],
        ["Took the time from each kitchen ticket until its last dish was ready.", "Took the time from the bill that guests asked for until it was paid."],
        [("Kitchen tickets", days.text), ("Bills", days.text)], "Sure, if the kitchen marks dishes as ready.",
    )  # fmt: skip


async def at_the_door(asking: Asking) -> Found:
    """Who waited for a table, how long, and who left. And how well the tables fit the groups that sat there."""
    context, days, zone = asking.context, asking.days, asking.place.zone
    groups = await waitlist.between(context, list(asking.outlets), zone, days.first, days.last)
    used = await orders.seats_used(context, list(asking.outlets), days.first, days.last)
    tables = [
        f"{many(row.times, 'time')} {many(row.guests, 'guest')} at a table for {row.seats}" for row in used[:MOST_SIZES]
    ]
    if not groups:
        facts: dict[str, object] = {
            **asking.about,
            "result": "nobody was on the waitlist on these days",
            "guests at tables": tables or "none",
        }
        return Found("the waitlist", facts, f"Nobody was on the waitlist, {days.text}.", sources=[("Waitlist", days.text)])  # fmt: skip

    def said(of: list[Row[Any]]) -> str:
        """Such as "9 groups, 3 of them left after 25 minutes, the others waited 18 minutes"."""
        left, seated = ([row.minutes for row in of if row.state == state] for state in ("left", "seated"))
        parts = [many(len(of), "group")]
        if left:
            parts.append(f"{len(left)} of them left after {round(sum(left) / len(left))} minutes")
        if seated:
            parts.append(f"{len(seated)} got a table after {round(sum(seated) / len(seated))} minutes")
        return ", ".join(parts)

    def by(key: Callable[[Row[Any]], str], names: Iterable[str]) -> list[str]:
        return [f"{name}: {said(of)}" for name in names if (of := [row for row in groups if key(row) == name])]

    left, before = sum(row.state == "left" for row in groups), await waitlist.between(context, list(asking.outlets), zone, days.first_before, days.last_before)  # fmt: skip
    facts = {
        **asking.about, "the waitlist": said(list(groups)), "before that": said(list(before)),
        "by size": by(lambda row: _size(row.guests), SIZES), "by weekday": by(lambda row: f"{row.day:%A}", WEEKDAYS),
        "by hour they came": by(lambda row: f"{row.hour}:00", [f"{hour}:00" for hour in range(24)]), "guests at tables": tables or "none",
    }  # fmt: skip
    return Found(
        "the waitlist", facts, f"**{left} of {many(len(groups), 'group')}** left without a table, {days.text}.",
        [table(["Group", ">Came", ">Left"], [
            [size, str(len(of)), str(sum(row.state == "left" for row in of))] for size in SIZES if (of := [row for row in groups if _size(row.guests) == size])
        ])],
        ["Counted the groups on the waitlist, how long they waited, and who left.", "Counted how many guests sat at tables of each size."],
        [("Waitlist", days.text), ("Bills", days.text)], "Sure, if someone marks the groups that leave.",
    )  # fmt: skip


def _size(guests: int) -> str:
    return SIZES[0 if guests < 3 else 1 if guests < 5 else 2]


def _last_weeks(asking: Asking, back: int = 0) -> Period:
    last = asking.place.opening_day - timedelta(days=1 + back * WEEKS * 7)
    return Period(list(asking.outlets), last - timedelta(days=WEEKS * 7 - 1), last)


async def whole_menu(asking: Asking) -> Found:
    """Every dish with its price, what it costs to make, and how often it sold."""
    context = asking.context
    now = {row.name: row.quantity for row in await figures.dishes(context, _last_weeks(asking))}
    before = {row.name: row.quantity for row in await figures.dishes(context, _last_weeks(asking, 1))}
    costs = {dish: recipes.cost_of(parts) for dish, parts in (await recipes.lines(context)).items()}
    lines, unsold = [], []
    menu = await editing.every_dish(context, context.outlet_id)
    for dish_id, dish, in_stock in menu[:MOST_DISHES]:
        price, cost, sold = dish.price_at(context.outlet_id), costs.get(dish_id), now.get(dish.name, 0)
        left = f"food {money(cost)}, {round(100 - cost * 100 / price)}% left" if cost is not None and price else "food cost not known"  # fmt: skip
        more = "".join((f", {dish.description}" if dish.description else "", "" if in_stock else ", not in stock now"))
        lines.append(f"{dish.name} ({dish.category}, {dish.food}): {money(price)}, {left}, sold {sold}, before {before.get(dish.name, 0)}{more}")  # fmt: skip
        if not sold:
            unsold.append(dish.name)
    facts: dict[str, object] = {
        "outlet": asking.where, "dishes": f"{len(menu):,}", "sold is about": f"the last {WEEKS} weeks, and before is the {WEEKS} weeks before", "menu": lines,
        "not sold once": unsold[:30] or "none",
    }  # fmt: skip
    return Found(
        "the menu", facts, f"{many(len(menu), 'dish', 'dishes')} are on the menu. {len(unsold):,} of them were not sold in {WEEKS} weeks.",
        [table(["Dish", ">Price"], [[dish.name, money(dish.price_at(context.outlet_id))] for _, dish, _ in menu if dish.name in unsold[:10]])] if unsold else [],
        ["Took the menu as it is now.", f"Counted each dish on the bills of the last {WEEKS} weeks."], [("Menu", "Now"), ("Bills", f"The last {WEEKS} weeks")], link=("See the menu", "/menu"),
    )  # fmt: skip


async def ordered_together(asking: Asking) -> Found:
    context, period = asking.context, _last_weeks(asking)
    bills = sum(row.bills for row in (await figures.sales(context, period)).values())
    names = {dish_id: dish.name for dish_id, dish, _ in await editing.every_dish(context, context.outlet_id)}
    pairs = []
    for row in await figures.together(context, period):
        # Each pair comes twice. The dish that is on more bills comes first.
        if row.dish in names and row.other in names and (row.with_dish, str(row.dish)) > (row.with_other, str(row.other)):  # fmt: skip
            pairs.append(row)
    pairs.sort(key=lambda row: -row.both)
    lines = [f"{names[row.dish]} and {names[row.other]}: {row.both} bills together, {row.with_dish} with {names[row.dish]}, {row.with_other} with {names[row.other]}" for row in pairs[:MOST_PAIRS]]  # fmt: skip
    facts: dict[str, object] = {"outlet": asking.where, "days": f"the last {WEEKS} weeks", "bills": f"{bills:,}", "dishes on the same bill": lines or "none"}  # fmt: skip
    plain = f"**{names[pairs[0].dish]} and {names[pairs[0].other]}** are ordered together most often, on {many(pairs[0].both, 'bill')}." if pairs else "No two dishes were on one bill yet."  # fmt: skip
    return Found(
        "dishes that are ordered together", facts, plain,
        [table(["Dishes", ">Bills"], [[f"{names[row.dish]} and {names[row.other]}", str(row.both)] for row in pairs[:10]])] if pairs else [],
        [f"Looked at which dishes were on the same bill in the last {WEEKS} weeks."], [("Bills", f"The last {WEEKS} weeks")],
    )  # fmt: skip
