"""An idea as the Back office shows it: its numbers, what the owner may choose, and what it brought in since the approval."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any, Literal, NamedTuple
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Row

from kosh import messaging, stock
from kosh.assistant.agent import measures
from kosh.assistant.agent.measures import A_CHANGE, Measured
from kosh.assistant.ideas.finding import COME_BACK, EVENING, MORE_TABLES, SAY_YES, WEEKDAYS, WEEKS
from kosh.assistant.periods import day_text
from kosh.assistant.queries import Block, bars, shares, table
from kosh.billing import figures
from kosh.billing.figures import Period
from kosh.core.context import Context
from kosh.core.words import amount_of, money
from kosh.counter import Here
from kosh.customers import people

WEEK = timedelta(days=7)
SEND_AT = time(11, 30)
RUNS_FOR = timedelta(days=30)
NO_WHATSAPP = "Kosh is not connected to WhatsApp yet, so it writes the messages down, but nobody gets them."
# How much of the expected money has to come.
BETTER, ENOUGH = 1.15, 0.75


class Plan(NamedTuple):
    when: list[str]
    # What the message is for, and its first words. None if there is no message.
    message: tuple[str, str] | None = None
    # Something more that the owner can switch off.
    extra: str | None = None
    # Whether it can also run at other outlets.
    is_everywhere: bool = False
    # What the price is for, and what Kosh suggests.
    price: tuple[str, int] | None = None


class Shown(NamedTuple):
    kind: str
    expected: str
    evidence: list[Block]
    # The small print under the numbers.
    remark: str
    # What happens after the approval.
    approved: str


def _numbers(rows: Sequence[Sequence[str]]) -> Block:
    return table(["", ">Now", ">Expected"], rows, title="How we worked it out")


def _parts(title: str, rows: Sequence[tuple[str, int]]) -> Block:
    return shares([(label, "", value) for label, value in rows]) | {
        "title": title, "bars": [{"label": label, "value": value, "text": f"{value}%"} for label, value in rows],
    }  # fmt: skip


def _food(facts: dict[str, Any], knows: bool) -> str:
    return (
        ""
        if knows
        else " Kosh does not know what this food costs you, so it counts 35% of the price. Write the recipe to make it exact."
    )


# ---------- what the owner can choose
def send_times(today: date) -> dict[str, date]:
    """The next days on which people read messages before lunch."""
    saturday = today + timedelta(days=(5 - today.weekday()) % 7 or 7)
    monday = today + timedelta(days=7 - today.weekday())
    return {
        "Tomorrow, 11:30 am": today + timedelta(days=1),
        "Saturday, 11:30 am": saturday,
        "Next Monday, 11:30 am": monday,
    }


def plan_of(row: Row[Any], today: date) -> Plan:
    facts = row.facts
    match row.kind:
        case "pair":
            return Plan([f"{facts['dish']} is on the bill"], extra="Also show on the guest QR menu", is_everywhere=True)
        case "buy-less":
            return Plan([f"Orders that come on a {WEEKDAYS[facts['weekday']]}", "Every order"])
        case "extra-captain":
            return Plan([f"{WEEKDAYS[facts['weekday']]} evening"], extra="Change the next roster too")
        case "kitchen-note":
            return Plan(["From now on"], message=("Note on the kitchen screen", facts["text"]))
        case "new-dish":
            new = facts["newDish"]
            return Plan(
                ["On the menu at once"],
                message=("What guests read about it", new["description"]),
                price=("Price", new["price"]),
            )
        case "change-price":
            return Plan(["At once"], price=(f"New price of {facts['dishes'][0]['name']}", facts["price"]))
        case "change-dish":
            [dish] = facts["dishes"]
            return Plan(
                ["At once"], message=(f"What guests read about {dish['name']}", facts["text"]), extra="Tell the kitchen too",
                price=("Price", facts["price"] or dish["price"]),
            )  # fmt: skip
        case "post":
            return Plan(["I look at the post first"], message=("What the post is about", facts["text"]))
        case "to-do":
            return Plan(["From today on"])
        case _:
            words = f"We miss you at {facts['restaurant']}. Come and eat with us again this month. We look forward to seeing you."
            return Plan(list(send_times(today)), message=("Message on WhatsApp", words))


# ---------- the numbers behind it
def _pair(row: Row[Any]) -> Shown:
    facts, dish, other = row.facts, row.facts["dish"], row.facts["other"]
    now, then = facts["rate"], round(facts["rate"] + SAY_YES * 100)
    return Shown(
        "Raise revenue", f"{money(row.worth)} more a month",
        [
            _parts(f"Bills with {dish}, last {WEEKS} weeks", [(f"With {other}", now), (f"Without {other}", 100 - now)]),
            _numbers([
                [f"Bills with {dish} in {WEEKS} weeks", f"{facts['bills']:,}", f"{facts['bills']:,}"],
                [f"Guests who take {other} with it", f"{now}%", f"{then}%"],
                [f"More {other} sold", "", f"{facts['more']:,}"],
                ["Left from each one after food", money(facts["earns"]), money(facts["earns"])],
                ["Extra each month", "", f"about {money(row.worth)}"],
            ]),
        ],
        f"This counts that 1 more guest in 10 says yes when asked.{_food(facts, facts['knowsCost'])}",
        f"From now on, the Counter suggests {other} when {dish} is on a bill.",
    )  # fmt: skip


def _buy_less(row: Row[Any]) -> Shown:
    facts = row.facts
    unit, less, name, day = (
        facts["unit"],
        amount_of(facts["less"], facts["unit"]),
        facts["item"],
        WEEKDAYS[facts["weekday"]],
    )
    weeks = [(date.fromisoformat(each), quantity) for each, quantity in facts["weeks"]]
    chart = bars(
        f"{name} thrown away on {day}s, {unit}",
        [(f"{each.day} {each:%b}", quantity) for each, quantity in weeks],
        "number",
    )
    chart["bars"] = [{"label": f"{each.day} {each:%b}", "value": round(quantity / 1000, 2)} for each, quantity in weeks]
    lost = sum(quantity for _, quantity in weeks)
    return Shown(
        "Save money", f"{money(row.worth)} saved a month",
        [
            chart,
            _numbers([
                [f"Thrown away on {WEEKS} {day}s", amount_of(lost, unit), "nothing"], ["Less on each order", "", less],
                ["Saved each month", "", f"about {money(row.worth)}"],
            ]),
        ],
        f"This counts that nothing is thrown away on {day}s any more. Order more again before a holiday.",
        f"Kosh takes {less} off when it suggests how much {name} to order.",
    )  # fmt: skip


def _extra_captain(row: Row[Any]) -> Shown:
    facts, day = row.facts, WEEKDAYS[row.facts["weekday"]]
    minutes = [(name[:3], each) for name, each in zip(WEEKDAYS, facts["by_weekday"], strict=True) if each is not None]
    remark = f"This counts {MORE_TABLES} more tables each {day} evening, and takes off food and pay."
    if facts["pay"] is None:
        remark = f"This counts {MORE_TABLES} more tables each {day} evening, and takes off food, but not the pay. Kosh does not know what your captains earn."
    return Shown(
        "Run better", f"{money(row.worth)} more a month",
        [
            bars("Minutes from order to food in the evening, by day", minutes, "number"),
            _numbers([
                [f"Tables on a {day} evening", str(facts["tables"]), str(facts["tables"] + MORE_TABLES)], ["Average bill", money(facts["average"]), money(facts["average"])],
                ["Food, of each ₹100", f"₹{facts['foodShare']}", f"₹{facts['foodShare']}"], ["Pay for the captain, one evening", "", money(facts["pay"]) if facts["pay"] else "not known"],
                ["Extra each month", "", f"about {money(row.worth)}"],
            ]),
        ],
        remark + ("" if facts["knowsFood"] else " The food cost is the usual one, because Kosh does not know yours yet."),
        f"Kosh now compares your {day} evenings with those before. See the roster for who comes.",
    )  # fmt: skip


def _invite_back(row: Row[Any]) -> Shown:
    facts = row.facts
    blocks: list[Block] = []
    if facts["favourites"]:
        many = [(name, round(count * 100 / facts["people"])) for name, count in facts["favourites"]]
        blocks.append(_parts("What they had most often", many))
    blocks.append(
        _numbers([
            ["Guests who get the message", "", f"{facts['agreed']:,}"], ["Guests who come back", "", f"{facts['back']:,}"],
            ["Average bill", money(facts["average"]), money(facts["average"])], ["Extra, one time", "", f"about {money(row.worth)}"],
        ])
    )  # fmt: skip
    return Shown(
        "Raise revenue", f"{money(row.worth)} more, one time", blocks,
        f"This counts that {round(COME_BACK * 100)} of 100 guests come back once. Only people who agreed to offers get the message.",
        f"The message is ready for {facts['agreed']} people at the time you chose. {NO_WHATSAPP}",
    )  # fmt: skip


# How the owner reads what an idea should change.
AIMS = {
    "dish-sales": "More {dish} sold", "sales": "Higher sales", "average-bill": "Higher bills", "rating": "Better ratings", "complaints": "Fewer guests say: {reason}",
    "kitchen-minutes": "Food is ready sooner", "paying-minutes": "Guests pay sooner", "groups-left": "Fewer groups leave", "food-cost": "Less spent on food", "wastage": "Less food thrown away",
}  # fmt: skip
AREAS = {
    "menu": "Better menu", "kitchen": "Better food", "service": "Better service", "prices": "Better prices", "sales": "Raise revenue", "stock": "Save money",
    "staff": "Run better", "guests": "Happier guests",
}  # fmt: skip
STARTS = {
    "kitchen-note": "The note stands on the kitchen screen now.", "new-dish": "It is on the menu now, at the counter and for guests.", "change-price": "The new price is on the menu now.",
    "change-dish": "The menu says it now.", "post": "Kosh writes the post with you.", "to-do": "Good. Now it is up to your team.",
}  # fmt: skip


def _thought(row: Row[Any]) -> Shown:
    """An idea that Kosh thought of itself: what it saw, and how it will know whether it worked."""
    goal = row.goal
    aim = AIMS[goal["measure"]].format(
        dish=goal.get("dish", ""), reason=measures.REASONS.get(goal.get("reason", ""), "")
    )
    return Shown(
        AREAS[row.area], aim, row.facts["blocks"], f"Kosh watches this: {measures.label(goal)}. Two weeks after you approve, you see here whether it changed.",
        STARTS[row.kind],
    )  # fmt: skip


def shown(row: Row[Any]) -> Shown:
    if row.goal:
        return _thought(row)
    match row.kind:
        case "pair":
            return _pair(row)
        case "buy-less":
            return _buy_less(row)
        case "extra-captain":
            return _extra_captain(row)
        case _:
            return _invite_back(row)


# ---------- what it brought in
type Verdict = Literal["better", "as-expected", "same", "below", "too-early"]


class Result(NamedTuple):
    # Paise a month, or once. None before two full weeks.
    actual: int | None
    verdict: Verdict
    chart: Block | None
    # Of all weeks together.
    earned: int
    # For ideas that aim at another figure than money.
    measured: Measured | None = None


async def result_of(context: Context, row: Row[Any], place: Here, every: Sequence[UUID]) -> Result:
    """Compares each full week since the approval with how it was before."""
    first = row.decided_on + timedelta(days=1)
    last_day = min(place.opening_day - timedelta(days=1), date.fromisoformat(row.plan["until"]))
    if row.goal:
        seen = await measures.measured(
            replace(context, outlet=row.outlet_id), place, row.goal, row.decided_on, last_day
        )
        return Result(None, _verdict(seen.better_by), None, 0, seen)
    weeks = [first + number * WEEK for number in range(max(0, ((last_day - first).days + 1) // 7))]
    outlets = [UUID(row.plan["outlet"])] if row.plan["outlet"] else list(every)
    own = replace(context, outlet=row.outlet_id)
    earned = [
        await _earned(own, row, place, Period(outlets, start, start + WEEK - timedelta(days=1))) for start in weeks
    ]
    chart = bars(
        f"{row.title}, each week",
        [(f"{start.day} {start:%b}", amount) for start, amount in zip(weeks, earned, strict=True)],
    )
    chart["labelled"] = sorted({0, len(weeks) - 1}) if weeks else []
    total = sum(earned)
    if len(weeks) < 2:
        return Result(None, "too-early", chart, total)
    actual = total if row.kind == "invite-back" else round(total / len(weeks) * WEEKS)
    part = actual / row.worth
    return Result(actual, "better" if part >= BETTER else "as-expected" if part >= ENOUGH else "below", chart, total)


def _verdict(better_by: int | None) -> Verdict:
    if better_by is None:
        return "too-early"
    return "better" if better_by >= A_CHANGE else "below" if better_by <= -A_CHANGE else "same"


async def _earned(context: Context, row: Row[Any], place: Here, week: Period) -> int:
    facts = row.facts
    match row.kind:
        case "pair":
            rows = await figures.together(context, week)
            found = next(
                (each for each in rows if str(each.dish) == facts["dishId"] and str(each.other) == facts["otherId"]),
                None,
            )
            if found is None:
                return 0
            more = found.both - found.with_dish * facts["both"] / facts["bills"]
            return max(0, round(more * facts["earns"]))
        case "buy-less":
            lost = sum(
                each.cost for each in await stock.wasted(context, week.first)
                if each.day <= week.last and str(each.item_id) == facts["itemId"] and each.day.weekday() == facts["weekday"]
            )  # fmt: skip
            return max(0, facts["cost"] // WEEKS - lost)
        case "extra-captain":
            days = await figures.on_days(context, replace(week, outlets=[row.outlet_id]), place.zone, EVENING)
            sales = sum(total for day, (_, total) in days.items() if day.weekday() == facts["weekday"])
            return max(0, round((sales - facts["sales"]) * (100 - facts["foodShare"]) / 100) - (facts["pay"] or 0))
        case _:
            got_it = await messaging.who_has(context, UUID(row.made["post"]))
            guests = [
                each.id for each in await people.everyone(context, place.zone, place.day) if each.mobile in got_it
            ]
            return sum((await figures.of_customers(context, week, guests)).values())


def at(day: date, zone: str) -> datetime:
    return datetime.combine(day, SEND_AT, ZoneInfo(zone))


def when_text(day: date) -> str:
    return f"{day_text(day)}, 11:30 am"
