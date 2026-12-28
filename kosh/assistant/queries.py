"""The fixed list of things that Ask Kosh can look up. Each one only reads, and only from the owner's own restaurant.

Gemini picks from this list and never writes a query. Every answer has `facts` for Gemini, a `plain` sentence for when Gemini
cannot help, and the tables and charts, which Gemini never sees.
"""

import difflib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from itertools import groupby
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import Row

from kosh import cash, stock
from kosh.assistant.periods import WEEKDAYS, Days, When, day_text, days_for, month_before
from kosh.assistant.privacy import Hidden
from kosh.billing import figures
from kosh.billing.figures import Period
from kosh.core.context import Context
from kosh.core.words import amount_of, money, whole_rupees
from kosh.counter import Here, here, store, team
from kosh.customers import people
from kosh.menu import editing
from kosh.stock import figures as food
from kosh.stock import suppliers

type Block = dict[str, object]
MODES = {"upi": "UPI", "cash": "Cash", "card": "Card", "online": "Paid online", "later": "To pay later"}
KINDS = {"dine-in": "Dine-in", "takeaway": "Takeaway", "pickup": "Pickup from the website"}
SURE = "Sure. These are your own bills."
SHOWN = 10
WEEKDAYS_FROM = 14
# How close a dish name has to be to what someone typed.
CLOSE = 0.7


class Lookup(BaseModel):
    what: Literal[
        "sales", "hours", "months", "kinds", "payments", "categories", "dishes", "one-dish", "given-away", "staff", "spending", "food-cost", "wastage",
        "supplier-dues", "guests", "one-guest", "guests-away", "stock", "one-item", "cash",
    ]  # fmt: skip
    when: When
    weekday: Literal["", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"] = Field(description="Only for last-weekday")  # fmt: skip
    first: str = Field(description="Only for dates: the first day as YYYY-MM-DD, otherwise empty")
    last: str = Field(description="Only for dates: the last day as YYYY-MM-DD, otherwise empty")
    outlet: str = Field(description="The name of an outlet from the list, or all. Empty for the one that is open now")
    name: str = Field(description="For one-dish, one-item and one-guest: the name from the lists. Otherwise empty")
    order: Literal["most", "least"]
    by: Literal["money", "number"] = Field(description="number if the question is about how many, otherwise money")
    from_hour: int = Field(description="Only for hours and months: from this hour, 0 to 23. Lunch is 12 to 16, dinner 19 to 24. Otherwise 0")  # fmt: skip
    to_hour: int = Field(description="Up to this hour, 1 to 24. Otherwise 24")


@dataclass
class Found:
    about: str
    facts: dict[str, object]
    # A sentence of our own.
    plain: str
    blocks: list[Block] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    sources: list[tuple[str, str]] = field(default_factory=list)
    sure: str = SURE
    link: tuple[str, str] | None = None


@dataclass(frozen=True)
class Asking:
    """One look-up, with the outlets and days that it is about."""

    context: Context
    place: Here
    lookup: Lookup
    outlets: dict[UUID, str]
    days: Days
    hidden: Hidden

    @property
    def period(self) -> Period:
        return Period(list(self.outlets), self.days.first, self.days.last)

    @property
    def before(self) -> Period:
        until = self.place.same_time(self.days.last, self.days.last_before)
        return Period(list(self.outlets), self.days.first_before, self.days.last_before, until)

    @property
    def where(self) -> str:
        return " and ".join(self.outlets.values())

    @property
    def hours(self) -> tuple[int, int]:
        first = min(max(self.lookup.from_hour, 0), 23)
        return first, min(max(self.lookup.to_hour, first + 1), 24)

    def link(self, label: str, page: str) -> tuple[str, str]:
        return label, f"{page}?from={self.days.first}&to={self.days.last}"

    @property
    def about(self) -> dict[str, object]:
        so_far = " so far" if self.days.last == self.place.opening_day else ""
        return {"outlet": self.where, "days": f"{self.days.text}{so_far}", "asked for": self.lookup.when.replace("-", " ")}  # fmt: skip


def percent(now: int, before: int) -> str:
    """ "12% more" """
    if not before:
        return "nothing to compare with"
    change = round((now - before) * 100 / before)
    return "about the same" if change == 0 else f"{abs(change)}% {'more' if change > 0 else 'less'}"


def many(count: int, one: str, more: str = "") -> str:
    return f"{count:,} {one if count == 1 else more or f'{one}s'}"


def table(columns: list[str], rows: Sequence[Sequence[object]], **more: object) -> Block:
    return {"kind": "table", "columns": columns, "rows": [list(row) for row in rows], **more}


def bars(title: str, found: Sequence[tuple[str, int]], unit: str = "rupees") -> Block:
    best = max(range(len(found)), key=lambda place: found[place][1], default=0)
    return {
        "kind": "bars", "title": title, "unit": unit, "bars": [{"label": label, "value": value} for label, value in found], "labelled": [best],
    }  # fmt: skip


def shares(found: Sequence[tuple[str, str, int]]) -> Block:
    """Lines of a name, a remark and an amount."""
    return {
        "kind": "shares", "bars": [{"label": label, "detail": detail, "value": value, "text": money(value)} for label, detail, value in found],
    }  # fmt: skip


def _nothing(asking: Asking, about: str) -> Found:
    return Found(
        about, {**asking.about, "result": "there are no bills for these days"},
        f"There are no bills for {asking.days.text} at {asking.where}.", steps=[f"Looked for bills at {asking.where}, {asking.days.text}."],
        sources=[("Bills", asking.days.text)],
    )  # fmt: skip


def hour_text(hour: int) -> str:
    hour %= 24
    return {0: "12 midnight", 12: "12 noon"}.get(hour, f"{hour % 12 or 12} {'am' if hour < 12 else 'pm'}")


# ---------- sales
def _total(rows: dict[UUID, Row[Any]], name: str) -> int:
    return sum(getattr(row, name) for row in rows.values())


async def sales(asking: Asking) -> Found:
    context, days = asking.context, asking.days
    now, before = await figures.sales(context, asking.period), await figures.sales(context, asking.before)
    total, bills, total_before = _total(now, "total"), _total(now, "bills"), _total(before, "total")
    if not bills and not total:
        return _nothing(asking, "sales")
    before_tax, discounts = _total(now, "before_tax"), _total(now, "discounts")
    average = whole_rupees(total / bills) if bills else 0
    facts: dict[str, object] = {
        **asking.about, "sales with GST (what people mean by sales)": money(total), "bills": f"{bills:,}", "guests": f"{_total(now, 'guests'):,}",
        "average bill": money(average), "net sales, before GST and after discounts": money(before_tax),
        "gross sales, before GST and before discounts": money(before_tax + discounts), "discounts": money(discounts),
        "GST collected": money(_total(now, "cgst") + _total(now, "sgst")), "CGST": money(_total(now, "cgst")), "SGST": money(_total(now, "sgst")),
        "compared with": {"days": days.text_before + (" up to the same time" if asking.before.until else ""), "sales with GST": money(total_before),
                          "bills": f"{_total(before, 'bills'):,}", "sales now are": percent(total, total_before)},
    }  # fmt: skip
    blocks: list[Block] = []
    if len(asking.outlets) > 1:
        ranked = sorted(asking.outlets, key=lambda outlet: -now[outlet].total)
        facts["by outlet, the most first"] = [
            f"{asking.outlets[outlet]}: {money(now[outlet].total)}, {many(now[outlet].bills, 'bill')}, {percent(now[outlet].total, before[outlet].total)} than before"
            for outlet in ranked
        ]
        blocks.append(
            table(["Outlet", ">Bills", ">Sales", ">Average bill"], [
                [asking.outlets[outlet], f"{now[outlet].bills:,}", money(now[outlet].total), money(whole_rupees(now[outlet].total / (now[outlet].bills or 1)))]
                for outlet in ranked
            ])
        )  # fmt: skip
    if days.many > 1:
        by_day = dict.fromkeys(days.every, 0)
        for row in await figures.by_day(context, asking.period):
            by_day[row.day] += row.total
        best, worst = max(by_day, key=lambda day: by_day[day]), min(by_day, key=lambda day: by_day[day])
        facts |= {
            "best day": f"{day_text(best)}, {money(by_day[best])}",
            "lowest day": f"{day_text(worst)}, {money(by_day[worst])}",
        }
        if days.many <= WEEKDAYS_FROM:
            facts["each day"] = [f"{day_text(day)}: {money(amount)}" for day, amount in by_day.items()]
        else:
            weekdays = _weekdays(by_day)
            facts["average of each weekday, the best first"] = [f"{name}: {money(amount)}" for name, amount in weekdays]
        if days.many <= 31:
            blocks.append(bars("Sales by day", [(f"{day.day} {day:%b}", amount) for day, amount in by_day.items()]))
        else:
            blocks.append(
                bars(
                    "Usual sales on each weekday",
                    sorted(_weekdays(by_day), key=lambda each: WEEKDAYS.index(each[0].lower())),
                )
            )
    compared = (
        f" That is {percent(total, total_before)} than {days.text_before}, {money(total_before)}."
        if total_before
        else ""
    )
    return Found(
        "sales", facts, f"{asking.where} made **{money(total)}** on {many(bills, 'bill')}, {days.text}.{compared}", blocks,
        [f"Added up **{many(bills, 'bill')}** of {asking.where}, {days.text}, with GST.", "Left out void bills and took off refunds.",
         f"Did the same for {days.text_before}" + (", up to the same time of day." if asking.before.until else ".")],
        [("Bills", days.text), ("Bills to compare with", days.text_before)], link=asking.link("See the bills", "/sales"),
    )  # fmt: skip


def _weekdays(by_day: dict[date, int]) -> list[tuple[str, int]]:
    found = []
    for name in WEEKDAYS:
        amounts = [amount for day, amount in by_day.items() if f"{day:%A}".lower() == name]
        if amounts:
            found.append((name.capitalize(), whole_rupees(sum(amounts) / len(amounts))))
    return sorted(found, key=lambda each: -each[1])


async def hours(asking: Asking) -> Found:
    context, days, zone = asking.context, asking.days, asking.place.zone
    first, last = asking.hours
    now = await figures.by_hour(context, asking.period, zone)
    bills = await figures.bills_by_hour(context, asking.period, zone)
    before = await figures.by_hour(context, asking.before, zone)
    wanted = [hour for hour in range(first, last) if hour in now or hour in bills or hour in before]
    if not any(hour in bills for hour in wanted):
        return _nothing(asking, "sales by hour")
    total, total_before = (sum(amounts.get(hour, 0) for hour in wanted) for amounts in (now, before))
    busiest = max(wanted, key=lambda hour: bills.get(hour, 0))
    best = max(wanted, key=lambda hour: now.get(hour, 0))
    span = "" if (first, last) == (0, 24) else f" from {hour_text(first)} to {hour_text(last)}"
    facts: dict[str, object] = {
        **asking.about, "hours": span.strip() or "the whole day", "sales with GST": money(total), "bills": f"{sum(bills.get(hour, 0) for hour in wanted):,}",
        "hour with the most bills": f"{hour_text(busiest)} to {hour_text(busiest + 1)}, {many(bills.get(busiest, 0), 'bill')}",
        "hour with the highest sales": f"{hour_text(best)} to {hour_text(best + 1)}, {money(now.get(best, 0))}",
        "each hour": [f"{hour_text(hour)}: {money(now.get(hour, 0))}, {many(bills.get(hour, 0), 'bill')}" for hour in wanted],
        "compared with": {"days": days.text_before, "sales with GST": money(total_before), "sales now are": percent(total, total_before)},
    }  # fmt: skip
    chart: Block = {
        "kind": "bars", "title": "Sales by hour", "unit": "rupees", "legend": [days.text, days.text_before], "labelled": [wanted.index(best)],
        "bars": [{"label": hour_text(hour).removesuffix(" noon"), "value": now.get(hour, 0), "before": before.get(hour, 0)} for hour in wanted],
    }  # fmt: skip
    return Found(
        "sales by hour", facts,
        f"{asking.where} made **{money(total)}**{span}, {days.text}. The most bills came between {hour_text(busiest)} and {hour_text(busiest + 1)}.",
        [chart], [f"Took the hour in which each bill of {days.text} was finished.", f"Did the same for {days.text_before}."],
        [("Bills", days.text), ("Bills to compare with", days.text_before)], link=asking.link("See the bills", "/sales"),
    )  # fmt: skip


async def months(asking: Asking) -> Found:
    """How sales changed over the last months, for each day, so that a month that is not over can be compared."""
    context, today, zone = asking.context, asking.place.opening_day, asking.place.zone
    first, last = asking.hours
    starts = [today.replace(day=1)]
    while len(starts) < 6:
        starts.append(month_before(starts[-1]))
    found: list[tuple[str, int]] = []
    for start in reversed(starts):
        end = min((start + timedelta(days=32)).replace(day=1), today) - timedelta(days=1)
        if end < start:
            continue
        sold = await figures.by_hour(context, Period(list(asking.outlets), start, end), zone)
        total = sum(amount for hour, amount in sold.items() if first <= hour < last)
        days_open = len({row.day for row in await figures.by_day(context, Period(list(asking.outlets), start, end))})
        if days_open:
            found.append((f"{start:%B}", whole_rupees(total / days_open)))
    if not found:
        return _nothing(asking, "sales by month")
    span = "" if (first, last) == (0, 24) else f" from {hour_text(first)} to {hour_text(last)}"
    (old, before), (new, now) = found[0], found[-1]
    facts: dict[str, object] = {
        "outlet": asking.where, "hours": span.strip() or "the whole day", "sales with GST for each day that was open": [f"{month}: {money(amount)}" for month, amount in found],
        f"{new} beside {old}": percent(now, before), "why it changed": "Kosh does not know",
    }  # fmt: skip
    return Found(
        "sales by month", facts, f"In {new}, {asking.where} makes **{money(now)}** a day{span}. In {old} it was {money(before)}.",
        [bars("Sales for each open day", found)], [f"Added up the bills of each month{span}.", "Divided by the days with a bill. Today is left out."],
        [("Bills", f"{old} to {new}")], "Sure about your sales. Kosh cannot say why they changed.",
    )  # fmt: skip


async def kinds(asking: Asking) -> Found:
    rows = await figures.by_kind(asking.context, asking.period)
    if not rows:
        return _nothing(asking, "kinds of bills")
    there = {row.kind for row in rows}
    lines = [(KINDS.get(row.kind, row.kind), many(row.bills, "bill"), row.total) for row in rows]
    facts: dict[str, object] = {
        **asking.about, "sales with GST by kind": [f"{name}: {money(amount)}, {bills}" for name, bills, amount in lines],
        "none of": [name for kind, name in KINDS.items() if kind not in there],
    }  # fmt: skip
    name, _, amount = lines[0]
    return Found(
        "dine-in, takeaway and pickup", facts, f"{name} brought in the most, **{money(amount)}**, {asking.days.text}.", [shares(lines)],
        [f"Added up the bills of {asking.where}, {asking.days.text}, by kind."], [("Bills", asking.days.text)], link=asking.link("See the bills", "/sales"),
    )  # fmt: skip


async def payments(asking: Asking) -> Found:
    found = await figures.by_mode(asking.context, asking.period)
    if not found:
        return _nothing(asking, "payments")
    lines = [
        (MODES[each.mode], many(each.bills, "bill"), each.amount)
        for each in sorted(found, key=lambda each: -each.amount)
    ]
    there = {each.mode for each in found}
    facts: dict[str, object] = {
        **asking.about, "received": [f"{name}: {money(amount)}, {bills}" for name, bills, amount in lines],
        "nothing came by": [name for mode, name in MODES.items() if mode not in there], "in total": money(sum(amount for *_, amount in lines)),
    }  # fmt: skip
    name, _, amount = lines[0]
    return Found(
        "payments", facts, f"Most of it came by **{name}, {money(amount)}**, {asking.days.text}.", [shares(lines)],
        [f"Added up the payments on the bills of {asking.days.text}.", "Took off what was given back."], [("Payments", asking.days.text)],
        link=asking.link("See payments", "/reports/payments"),
    )  # fmt: skip


async def categories(asking: Asking) -> Found:
    found = await figures.by_category(asking.context, asking.period)
    if not found:
        return _nothing(asking, "categories")
    total = sum(amount for _, amount in found) or 1
    lines = [(name, f"{round(amount * 100 / total)}% of sales", amount) for name, amount in found]
    ranked = lines if asking.lookup.order == "most" else lines[::-1]
    facts = {**asking.about, f"sales with GST by category, the {asking.lookup.order} first": [f"{name}: {money(amount)}, {share}" for name, share, amount in ranked[:20]]}  # fmt: skip
    name, share, amount = ranked[0]
    return Found(
        "categories", facts, f"**{name}** brought in the {asking.lookup.order}, {money(amount)}, {asking.days.text}. That is {share}.",
        [shares(ranked[:SHOWN])], ["Shared each bill out over its dishes, by what they cost."], [("Bills", asking.days.text)],
        link=asking.link("See categories", "/reports/categories"),
    )  # fmt: skip


# ---------- dishes
async def dishes(asking: Asking) -> Found:
    rows = await figures.dishes(asking.context, asking.period)
    if not rows:
        return _nothing(asking, "dishes")
    least, by_number = asking.lookup.order == "least", asking.lookup.by == "number"

    def ranked(name: str) -> list[Row[Any]]:
        return sorted(rows, key=lambda row: (getattr(row, name) if least else -getattr(row, name), row.name))

    by_money, by_quantity = ranked("amount"), ranked("quantity")
    top = (by_quantity if by_number else by_money)[:SHOWN]
    word = asking.lookup.order
    facts: dict[str, object] = {
        **asking.about, "different dishes sold": f"{len(rows):,}",
        f"sold the {word} by number": f"{by_quantity[0].name}, {by_quantity[0].quantity:,} plates",
        f"brought in the {word} money": f"{by_money[0].name}, {money(by_money[0].amount)} before GST, {by_money[0].quantity:,} plates",
        f"list by {asking.lookup.by}, the {word} first": [f"{row.name}: {row.quantity:,} plates, {money(row.amount)} before GST" for row in top],
    }  # fmt: skip
    first = top[0]
    said = f"{many(first.quantity, 'plate')}, {money(first.amount)} before GST"
    return Found(
        "dishes", facts, f"**{first.name}** {'sold' if by_number else 'brought in'} the {word}, {asking.days.text}: {said}.",
        [shares([(row.name, f"{row.quantity:,} sold", row.amount) for row in top])],
        [f"Counted every dish on the bills of {asking.days.text}.", f"Put them in order by {'number' if by_number else 'the money they brought in, before GST and discounts'}."],
        [("Bills", asking.days.text)], link=asking.link("See item sales", "/reports/items"),
    )  # fmt: skip


def closest(wanted: str, names: Sequence[str]) -> str | None:
    """The name that someone probably means."""
    exact = {name.lower(): name for name in reversed(names)}
    if wanted.lower() in exact:
        return exact[wanted.lower()]
    found = difflib.get_close_matches(wanted.lower(), list(exact), n=1, cutoff=CLOSE)
    return exact[found[0]] if found else None


def _unknown(about: str, wanted: str, where: str) -> Found:
    return Found(
        about, {"result": f"there is no such name in {where}", "asked for": wanted}, f"I did not find “{wanted}” in {where}.",
        steps=[f"Looked for “{wanted}” in {where}."], sure="Check the spelling, or ask for another name.",
    )  # fmt: skip


async def one_dish(asking: Asking) -> Found:
    context, days = asking.context, asking.days
    rows = {row.name: row for row in await figures.dishes(context, asking.period)}
    earlier = {row.name: row for row in await figures.dishes(context, asking.before)}
    menu = {dish.name: dish for _, dish, _ in await editing.every_dish(context, asking.place.outlet)}
    name = closest(asking.lookup.name, [*menu, *(name for name in rows if name not in menu)])
    if name is None:
        return _unknown("one dish", asking.lookup.name, "your menu")
    quantity, amount = (rows[name].quantity, rows[name].amount) if name in rows else (0, 0)
    quantity_before = earlier[name].quantity if name in earlier else 0
    facts: dict[str, object] = {
        **asking.about, "dish": name, "plates sold": f"{quantity:,}", "sales before GST and discounts": money(amount),
        "compared with": {"days": days.text_before, "plates sold": f"{quantity_before:,}", "now it is": percent(quantity, quantity_before)},
    }  # fmt: skip
    if name in menu:
        facts["usual price now"] = money(menu[name].price)
    blocks = [table(["", ">Plates", ">Before GST"], [
        [days.text, f"{quantity:,}", money(amount)], [days.text_before, f"{quantity_before:,}", money(earlier[name].amount if name in earlier else 0)],
    ])]  # fmt: skip
    return Found(
        "one dish", facts, f"You sold **{quantity:,} {name}**, {days.text}, for {money(amount)} before GST.", blocks,
        [f"Counted {name} on the bills of {days.text}.", f"Did the same for {days.text_before}."], [("Bills", days.text), ("Bills to compare with", days.text_before)],
        link=asking.link("See item sales", "/reports/items"),
    )  # fmt: skip


# ---------- people
async def staff(asking: Asking) -> Found:
    captains = await figures.by_person(asking.context, asking.period, "captain")
    known = {row.id for row in captains}
    billers = [row for row in await figures.by_person(asking.context, asking.period, "biller") if row.id not in known]
    if not captains and not billers:
        return _nothing(asking, "staff")

    def lines(rows: Sequence[Row[Any]]) -> list[Row[Any]]:
        return sorted(rows, key=lambda row: row.sales, reverse=asking.lookup.order == "most")

    captains, billers = lines(captains), lines(billers)
    first = (captains or billers)[0]
    facts: dict[str, object] = {
        **asking.about, "captains, by the tables they served": [f"{row.name}: {money(row.sales)}, {many(row.bills, 'bill')}" for row in captains] or "none",
        "others, by the money they took": [f"{row.name}, {row.title}: {money(row.sales)}, {many(row.bills, 'bill')}, discounts {money(row.discounts)}" for row in billers] or "none",
    }  # fmt: skip
    return Found(
        "staff", facts, f"**{first.name}** sold the {asking.lookup.order}, {money(first.sales)} on {many(first.bills, 'bill')}, {asking.days.text}.",
        [table(["Name", ">Bills", ">Sales", ">Average bill"], [[row.name, f"{row.bills:,}", money(row.sales), money(whole_rupees(row.sales / (row.bills or 1)))] for row in [*captains, *billers]])],
        ["Added up the bills of each captain by the tables they served.", "Everyone else counts with the bills they took money for."],
        [("Bills", asking.days.text)], link=asking.link("See staff performance", "/reports/staff"),
    )  # fmt: skip


async def _everyone(asking: Asking) -> Sequence[Row[Any]]:
    return await people.everyone(asking.context, asking.place.zone, asking.place.day)


def _guest_rows(rows: Sequence[Row[Any]]) -> Block:
    return table(["Name", "Last visit", ">Visits", ">Spent"], [
        [{"text": row.name, "link": f"/customers/{row.id}", "strong": True}, f"{row.last_visit.day} {row.last_visit:%B}" if row.last_visit else "", f"{row.visits:,}", money(row.spent)]
        for row in rows
    ])  # fmt: skip


OF_GUESTS = "Sure for guests who gave their mobile number."


async def guests(asking: Asking) -> Found:
    rows = await _everyone(asking)
    if not rows:
        return Found(
            "guests", {"result": "no customer is saved yet"}, "No customer is saved in Kosh yet.", sure=OF_GUESTS
        )
    new = [row for row in rows if row.since and asking.days.first <= row.since <= asking.days.last]
    top = sorted(rows, key=lambda row: -row.spent)[:5]
    groups = {name: sum(1 for row in rows if row.group_name == name) for name in ("Regular", "New", "Not seen lately")}
    facts: dict[str, object] = {
        **asking.about, "customers saved in Kosh": f"{len(rows):,}", "new on these days": f"{len(new):,}", "regulars": f"{groups['Regular']:,}",
        "regulars who have not come for 45 days": f"{groups['Not seen lately']:,}", "agreed to offers": f"{sum(1 for row in rows if row.agreed):,}",
        "spent the most since they are known": [f"{asking.hidden.customer(row.id, row.name)}: {money(row.spent)}, {many(row.visits, 'visit')}" for row in top],
    }  # fmt: skip
    return Found(
        "guests", facts, f"Kosh knows **{many(len(rows), 'customer')}**. {len(new):,} of them came for the first time on {asking.days.text}.",
        [_guest_rows(top)], ["Counted the customers whose mobile number was saved.", "Added up what each of them spent."], [("Customers", "Today")], OF_GUESTS,
        ("See customers", "/customers"),
    )  # fmt: skip


async def guests_away(asking: Asking) -> Found:
    away = [row for row in await _everyone(asking) if row.group_name == "Not seen lately"]
    top = sorted(away, key=lambda row: -row.spent)[:5]
    agreed = sum(1 for row in away if row.agreed)
    facts: dict[str, object] = {
        "regulars who have not come for 45 days or more": f"{len(away):,}", "of them agreed to offers": f"{agreed:,}",
        "these spent the most": [f"{asking.hidden.customer(row.id, row.name)}: {money(row.spent)}, last visit {day_text(row.last_visit)}" for row in top],
    }  # fmt: skip
    return Found(
        "regulars who stopped coming", facts, f"**{many(len(away), 'regular')}** have not come for 45 days or more. {agreed:,} of them agreed to offers.",
        [_guest_rows(top)] if top else [], ["Looked for guests with 4 visits or more.", "Kept the ones whose last bill is 45 days old or more."],
        [("Customers", "Today")], OF_GUESTS, ("See all of them", "/customers?show=away"),
    )  # fmt: skip


async def one_guest(asking: Asking) -> Found:
    hidden, wanted = asking.hidden, asking.lookup.name.strip()
    row = None
    if wanted in hidden.customers:
        row = await people.one(asking.context, hidden.customers[wanted], asking.place.zone, asking.place.day)
    if row is None:
        return _unknown("one guest", wanted or "this guest", "your customers")
    likes = [each.dish for each in await people.favourites(asking.context, row.id, asking.place.day)]
    facts: dict[str, object] = {
        "guest": wanted, "visits": f"{row.visits:,}", "spent in total": money(row.spent), "spent this month": money(row.this_month),
        "average bill": money(whole_rupees(people.average(row))), "last visit": day_text(row.last_visit) if row.last_visit else "never",
        "usually has": likes or "not known yet", "agreed to offers": "yes" if row.agreed else "no",
    }  # fmt: skip
    return Found(
        "one guest", facts, f"{wanted} came **{many(row.visits, 'time')}** and spent {money(row.spent)}.", [_guest_rows([row])],
        ["Added up the bills with the mobile number of this guest."], [("Customers", "Today")], OF_GUESTS, ("See this guest", f"/customers/{row.id}"),
    )  # fmt: skip


# ---------- money that goes out
async def given_away(asking: Asking) -> Found:
    rows = await figures.given_away(asking.context, asking.period)
    names = {"discount": "Discounts", "refund": "Refunds", "void": "Void bills", "cancelled": "Cancelled bills"}
    of = {what: [row for row in rows if row.what == what] for what in names}
    free = [row for row in of["discount"] if row.percent == 100]
    facts: dict[str, object] = {
        **asking.about, "discounts given": money(sum(row.amount for row in of["discount"])), "bills with a discount": f"{len(of['discount']):,}",
        "no-charge (complimentary) bills, with 100% discount": f"{len(free):,}", "value of no-charge bills": money(sum(row.amount for row in free)),
        "refunds": f"{len(of['refund']):,}, {money(sum(row.amount for row in of['refund']))}",
        "void bills": f"{len(of['void']):,}, {money(sum(row.amount for row in of['void']))}",
        "printed bills that were cancelled": f"{len(of['cancelled']):,}, {money(sum(row.amount for row in of['cancelled']))}",
    }  # fmt: skip
    by_person: dict[str, list[int]] = {}
    for row in of["discount"]:
        by_person.setdefault(row.by or "Kosh", []).append(row.amount)
    facts["discounts by person"] = [f"{name}: {money(sum(amounts))} on {many(len(amounts), 'bill')}" for name, amounts in sorted(by_person.items(), key=lambda each: -sum(each[1]))]  # fmt: skip
    return Found(
        "discounts, refunds and cancelled bills", facts,
        f"You gave **{money(sum(row.amount for row in of['discount']))}** in discounts on {many(len(of['discount']), 'bill')}, {asking.days.text}.",
        [table(["", ">Bills", ">Amount"], [[name, f"{len(of[what]):,}", money(sum(row.amount for row in of[what]))] for what, name in names.items()])],
        [f"Looked at every discount, refund, void and cancelled bill of {asking.days.text}."], [("Bills and credit notes", asking.days.text)],
        link=asking.link("See who gave what", "/reports/leaks"),
    )  # fmt: skip


async def spending(asking: Asking) -> Found:
    context, days, outlets = asking.context, asking.days, list(asking.outlets)
    costs = await store.food_cost(context, outlets, days.first, days.last)
    food_cost = whole_rupees(sum(cost for cost, _ in costs.values()))
    pay = [await team.cost(context, outlet, days.first, days.last) for outlet in outlets]
    sold = await figures.sales(context, asking.period)
    wasted = 0
    for outlet in outlets:
        wasted += sum(row.worth for row in await food.use(replace(context, outlet=outlet), days.first, days.last))
    lines = [("Food and drinks", "from recipes and wastage", food_cost), ("Discounts", "", _total(sold, "discounts"))]
    unknown = ["rent", "gas", "electricity"]
    facts: dict[str, object] = {**asking.about, "food and drinks": money(food_cost), "discounts": money(_total(sold, "discounts")), "part of the food that was wasted or missing": money(whole_rupees(wasted))}  # fmt: skip
    if any(each is not None for each in pay):
        staff_pay = whole_rupees(sum(each or 0 for each in pay))
        lines.append(("Staff pay", "for these days", staff_pay))
        facts["staff pay"] = asking.hidden.amount(money(staff_pay))
    else:
        unknown.append("staff pay, because no pay is written down yet")
    if not costs:
        unknown.append("food, because no dish has a recipe yet")
    lines.sort(key=lambda each: -each[2])
    facts |= {"in order, the most first": [name for name, *_ in lines], "not in Kosh, so not counted": unknown, "sales before GST": money(_total(sold, "before_tax")),
              "profit": "Kosh cannot know it, because these costs are missing"}  # fmt: skip
    name, _, amount = lines[0]
    return Found(
        "what the money went on", facts, f"Most of it went on **{name.lower()}, {money(amount)}**, {days.text}. {', '.join(unknown).capitalize()} are not in Kosh.",
        [shares(lines)], ["Food: what the recipes say, with the prices you paid, and what was thrown away.", "Pay: monthly pay for the days that were worked.", "Discounts as they were given."],
        [("Bills and recipes", days.text), ("Staff", "Monthly pay")], "Sure about what is in Kosh. Rent, gas and electricity are not, so Kosh cannot know your profit.",
        asking.link("See food cost", "/reports/food-cost"),
    )  # fmt: skip


async def food_cost(asking: Asking) -> Found:
    days, outlets = asking.days, list(asking.outlets)
    now = await store.food_cost(asking.context, outlets, days.first, days.last)
    before = await store.food_cost(asking.context, outlets, days.first_before, days.last_before)
    cost, covered = (sum(each[place] for each in now.values()) for place in (0, 1))
    cost_before, covered_before = (sum(each[place] for each in before.values()) for place in (0, 1))
    if not covered:
        return Found(
            "food cost", {**asking.about, "result": "not known, because no dish that was sold has a recipe"}, "Kosh cannot know your food cost yet, because the dishes you sold have no recipe.",
            steps=["Looked for dishes with a recipe on your bills."], sources=[("Recipes", "Today")], sure="Write recipes for your best dishes first.", link=("Write recipes", "/stock/recipes"),
        )  # fmt: skip
    share = f"{cost * 100 / covered:.1f}%"
    facts: dict[str, object] = {
        **asking.about, "food cost": share, "food cost in rupees": money(whole_rupees(cost)), "sales before GST of dishes with a recipe": money(covered),
        "compared with": {"days": days.text_before, "food cost": f"{cost_before * 100 / covered_before:.1f}%" if covered_before else "not known"},
    }  # fmt: skip
    return Found(
        "food cost", facts, f"Your food cost is **{share}**, {days.text}.", [],
        ["Added up what the recipes say, and what was thrown away or missing.", "Divided it by the sales of the dishes with a recipe, before GST."],
        [("Bills and recipes", days.text)], "Sure for dishes with a recipe. The others are not counted.", asking.link("See food cost", "/reports/food-cost"),
    )  # fmt: skip


async def supplier_dues(asking: Asking) -> Found:
    owed = [row for row in await suppliers.everyone(asking.context) if row.due > 0]
    if not owed:
        return Found("supplier dues", {"result": "nothing is owed to any supplier"}, "You do not owe any supplier.", steps=["Compared deliveries with payments."], sources=[("Suppliers", "Today")], link=("See suppliers", "/stock/suppliers"))  # fmt: skip
    total = sum(row.due for row in owed)
    facts: dict[str, object] = {
        "owed in total": money(total), "suppliers": f"{len(owed):,}",
        "the most urgent first": [f"{row.name}: {money(row.due)}, pay by {day_text(row.pay_by)}{', late' if row.pay_by < asking.place.day else ''}" for row in owed],
    }  # fmt: skip
    return Found(
        "supplier dues", facts, f"You owe **{money(total)}** to {many(len(owed), 'supplier')}. {owed[0].name} comes first.",
        [table(["Supplier", "Pay by", ">Due"], [[row.name, f"{row.pay_by.day} {row.pay_by:%B}", money(row.due)] for row in owed], sum=["Total", "", money(total)])],
        ["Added up deliveries that you chose to pay later.", "Took off the payments you recorded."], [("Suppliers", "Today")],
        "Sure, if every payment was recorded in Kosh.", ("See suppliers", "/stock/suppliers"),
    )  # fmt: skip


async def money_in_the_till(asking: Asking) -> Found:
    outlet, days = asking.place.outlet, asking.days
    reports = await cash.reports_between(asking.context, outlet, days.first, days.last)
    if not reports:
        return Found("cash", {**asking.about, "result": "no day was closed on these days"}, f"No day was closed, {days.text}.", sources=[("Day reports", days.text)], link=asking.link("See day reports", "/reports/z"))  # fmt: skip
    wrong = [(day, row.report["report"]["cash_difference"], cash.why_different(row)) for day, row in sorted(reports.items()) if row.report["report"]["cash_difference"]]  # fmt: skip
    lines = [f"{day_text(day)}: {money(abs(amount))} {'missing' if amount < 0 else 'too much'}{f', {why}' if why else ''}" for day, amount, why in wrong]  # fmt: skip
    total = sum(amount for _, amount, _ in wrong)
    facts: dict[str, object] = {**asking.about, "closed days": f"{len(reports):,}", "days on which cash was wrong": lines or "none", "together": f"{money(abs(total))} {'missing' if total < 0 else 'too much'}"}  # fmt: skip
    return Found(
        "cash", facts, f"Cash was wrong on **{many(len(wrong), 'day')}** of {len(reports):,}, {days.text}." if wrong else f"The cash was right on every closed day, {days.text}.",
        [table(["Day", ">Difference", "Reason"], [[f"{day.day} {day:%B}", money(amount), why] for day, amount, why in wrong])] if wrong else [],
        ["Compared the counted cash with what should have been there."], [("Day reports", days.text)], "Sure. The tills were counted by your staff.", asking.link("See day reports", "/reports/z"),
    )  # fmt: skip


# ---------- the store
def when_text(at: datetime | None, asking: Asking) -> str:
    if at is None:
        return "not soon"
    local = at.astimezone(ZoneInfo(asking.place.zone))
    ahead = (local.date() - asking.place.calendar_day).days
    day = {0: "today", 1: "tomorrow"}.get(ahead, f"{local:%A} {local.day} {local:%B}")
    return f"{day} around {hour_text(local.hour)}"


FAIRLY_SURE = "Fairly sure. It uses the same weekdays of the last four weeks. A big booking can change it."


def _stock_steps(asking: Asking) -> tuple[list[str], list[tuple[str, str]]]:
    return ["Took what is in stock now.", "Took off what each weekday usually uses."], [
        ("Stock", "Now"),
        ("Bills and recipes", "The last 28 days"),
    ]


async def running_out(asking: Asking) -> Found:
    out = await store.running_out(asking.context)
    steps, sources = _stock_steps(asking)
    link = ("See stock", "/stock")
    if not out:
        return Found("what runs out", {"outlet": asking.place.details.outlet, "result": "nothing has to be ordered now"}, "Nothing has to be ordered now.", steps=steps, sources=sources, sure=FAIRLY_SURE, link=link)  # fmt: skip
    facts: dict[str, object] = {
        "outlet": asking.place.details.outlet,
        "has to be ordered now": [f"{item.name}: {amount_of(item.quantity, item.unit)} left, ends {when_text(item.runs_out_at, asking)}, supplier {item.supplier or 'none'}" for item in out],
    }  # fmt: skip
    return Found(
        "what runs out", facts, f"**{many(len(out), 'item')}** run out soon. {out[0].name} ends first, {when_text(out[0].runs_out_at, asking)}.",
        [table(["Item", ">In stock", "Lasts until", ">Usual order"], [
            [{"text": item.name, "link": f"/stock/item/{item.id}"}, amount_of(item.quantity, item.unit), when_text(item.runs_out_at, asking), amount_of(item.suggested, item.unit)] for item in out
        ])], steps, sources, FAIRLY_SURE, link,
    )  # fmt: skip


async def one_item(asking: Asking) -> Found:
    items = {item.name: item for item in await stock.levels(asking.context, await store.kitchen(asking.context))}
    name = closest(asking.lookup.name, list(items)) or closest(
        asking.lookup.name, [each.split(",")[0] for each in items]
    )
    item = items.get(name or "") or next(
        (each for own, each in items.items() if name and own.split(",")[0] == name), None
    )
    if item is None:
        return _unknown("one item in stock", asking.lookup.name, "your stock")
    left, lasts = amount_of(item.quantity, item.unit), when_text(item.runs_out_at, asking)
    known = "not known yet, because it is counted for too short a time" if item.is_learning else lasts
    facts: dict[str, object] = {
        "outlet": asking.place.details.outlet, "item": item.name, "in stock": left, "runs out": known, "used each day": amount_of(item.used_each_day, item.unit),
        "on its way": amount_of(item.coming, item.unit) if item.coming else "nothing", "supplier": item.supplier or "none", "last price": f"{money(item.price)} for 1 {item.unit}",
    }  # fmt: skip
    steps, sources = _stock_steps(asking)
    return Found(
        "one item in stock", facts, f"You have **{left}** of {item.name}. It runs out: {known}.", [], steps, sources, FAIRLY_SURE, (f"See {item.name}", f"/stock/item/{item.id}"),
    )  # fmt: skip


async def wastage(asking: Asking) -> Found:
    rows = [row for row in await stock.wasted(asking.context, asking.days.first) if row.at.astimezone(ZoneInfo(asking.place.zone)).date() <= asking.days.last]  # fmt: skip
    if not rows:
        return Found("wastage", {**asking.about, "result": "nothing was written down as thrown away"}, f"Nothing was written down as thrown away, {asking.days.text}.", sources=[("Wastage", asking.days.text)], link=("See wastage", "/stock/wastage"))  # fmt: skip
    by_item = []
    for name, own in groupby(sorted(rows, key=lambda row: row.name), key=lambda row: row.name):
        lines = list(own)
        by_item.append(
            (
                name,
                amount_of(sum(row.quantity for row in lines), lines[0].unit),
                whole_rupees(sum(row.cost for row in lines)),
            )
        )
    by_item.sort(key=lambda each: -each[2])
    total = sum(cost for *_, cost in by_item)
    facts: dict[str, object] = {**asking.about, "thrown away in total": money(total), "by item, the most first": [f"{name}: {quantity}, {money(cost)}" for name, quantity, cost in by_item[:SHOWN]]}  # fmt: skip
    return Found(
        "wastage", facts, f"Food for **{money(total)}** was thrown away, {asking.days.text}. The most was {by_item[0][0]}, {money(by_item[0][2])}.",
        [shares(by_item[:SHOWN])], ["Added up what your staff wrote down as thrown away."], [("Wastage", asking.days.text)], "Sure, if everything was written down.", ("See wastage", "/stock/wastage"),
    )  # fmt: skip


QUERIES: dict[str, Callable[[Asking], Awaitable[Found]]] = {
    "sales": sales, "hours": hours, "months": months, "kinds": kinds, "payments": payments, "categories": categories, "dishes": dishes,
    "one-dish": one_dish, "given-away": given_away, "staff": staff, "spending": spending, "food-cost": food_cost, "wastage": wastage,
    "supplier-dues": supplier_dues, "guests": guests, "one-guest": one_guest, "guests-away": guests_away, "stock": running_out,
    "one-item": one_item, "cash": money_in_the_till,
}  # fmt: skip


def outlets_for(wanted: str, every: Sequence[tuple[UUID, str]], open_now: UUID) -> dict[UUID, str]:
    if wanted.strip().lower() == "all":
        return dict(every)
    name = closest(wanted.strip(), [name for _, name in every]) if wanted.strip() else None
    return {outlet: own for outlet, own in every if own == name} or {
        outlet: own for outlet, own in every if outlet == open_now
    }


async def look_up(context: Context, lookup: Lookup, every: Sequence[tuple[UUID, str]], hidden: Hidden) -> Found:
    outlets = outlets_for(lookup.outlet, every, context.outlet_id)
    context = replace(context, outlet=next(iter(outlets)))
    place = await here(context)
    days = days_for(lookup.when, place.opening_day, weekday=lookup.weekday, first=lookup.first, last=lookup.last)
    return await QUERIES[lookup.what](Asking(context, place, lookup, outlets, days, hidden))
