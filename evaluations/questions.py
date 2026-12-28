"""A hundred questions of an owner, 35 of them in Hinglish and 10 in Hindi. Each right answer comes from a query written only for
this, so a mistake in Kosh's own figures would show too."""

import calendar
import json
import re
from collections.abc import Mapping
from datetime import date, timedelta
from pathlib import Path
from typing import Any, NamedTuple
from uuid import UUID

from kosh.assistant.numbers import HINDI_LETTERS
from kosh.core.database import Transaction


class Question(NamedTuple):
    id: int
    question: str
    language: str
    # Which of the right answers below.
    truth: str
    days: str
    # A dish, a way to pay, a kind of bill, an outlet, an item or a supplier.
    about: str


def every() -> list[Question]:
    return [Question(**each) for each in json.loads(Path(__file__).with_name("questions.json").read_text("utf-8"))]


def days_of(name: str, today: date) -> tuple[date, date]:
    def ago(days: int) -> date:
        return today - timedelta(days=days)

    monday, first = ago(today.weekday()), today.replace(day=1)
    end_of_last = first - timedelta(days=1)
    # The last one before today.
    saturday, sunday = ago((today.weekday() - 5) % 7 or 7), ago((today.weekday() - 6) % 7 or 7)
    return {
        "": (today, today), "today": (today, today), "yesterday": (ago(1), ago(1)), "day-before-yesterday": (ago(2), ago(2)),
        "same-day-last-week": (ago(7), ago(7)), "this-week": (monday, today), "last-week": (monday - timedelta(days=7), monday - timedelta(days=1)),
        "last-7-days": (ago(6), today), "last-30-days": (ago(29), today), "last-8-weeks": (ago(55), today), "this-month": (first, today),
        "last-month": (end_of_last.replace(day=1), end_of_last), "last-saturday": (saturday, saturday), "last-sunday": (sunday, sunday),
        "last-weekend": (sunday - timedelta(days=1), sunday),
    }[name]  # fmt: skip


# ---------- right answers
# Bills that count, and what was given back later.
SOLD = "select * from billing.bills where outlet_id = :outlet and business_day between :first and :last and state in ('paid', 'on-account', 'unpaid')"  # fmt: skip
NOTES = "select * from billing.credit_notes where outlet_id = :outlet and business_day between :first and :last"
GOOD = f"select * from ({SOLD}) b where not exists (select 1 from billing.credit_notes v where v.bill_id = b.id and v.kind = 'void' and v.business_day <= :last)"  # noqa: S608
WITHOUT_VOID = f"coalesce((select sum(b.discount + b.points) from ({NOTES}) n join billing.bills b on b.id = n.bill_id where n.kind = 'void'), 0)"  # noqa: S608
LINES = f"select l.name, sum(l.quantity) / 1000 as plates, sum(l.amount) as amount from ({GOOD}) g join billing.bill_lines l on l.bill_id = g.id group by 1"  # noqa: S608


def _less_notes(column: str) -> str:
    return f"select coalesce((select sum({column}) from ({SOLD}) s), 0) - coalesce((select sum({column}) from ({NOTES}) n), 0)"  # noqa: S608


MONEY = {
    "total_billed": _less_notes("total"),
    "net_sales": _less_notes("taxable"),
    "gross_sales": f"{_less_notes('taxable')} + (select coalesce(sum(discount + points), 0) from ({SOLD}) d) - {WITHOUT_VOID}",  # noqa: S608
    "gst": _less_notes("cgst + sgst"),
    "cgst": _less_notes("cgst"),
    "discounts": f"select coalesce(sum(discount + points), 0) - {WITHOUT_VOID} from ({SOLD}) d",  # noqa: S608
    "avg_bill": f"select ({_less_notes('total')}) / nullif((select count(*) from ({GOOD}) g), 0)",  # noqa: S608
    "nc_value": f"select coalesce(sum(discount), 0) from ({GOOD}) g where discount = subtotal",  # noqa: S608
    "received": f"select coalesce((select sum(p.amount - p.extra) from ({SOLD}) s join payments.payments p on p.order_id = s.order_id where p.method = :about), 0)"  # noqa: S608
    f" - coalesce((select sum(r.amount) from ({NOTES}) n join payments.refunds r on r.credit_note_id = n.id where r.method = :about), 0)",
    "type_sales": f"select coalesce((select sum(total) from ({SOLD}) s where kind = :about), 0)"  # noqa: S608
    f" - coalesce((select sum(n.total) from ({NOTES}) n join billing.bills b on b.id = n.bill_id where b.kind = :about), 0)",
    "item_sales": f"select coalesce((select amount from ({LINES}) l where name = :about), 0)",  # noqa: S608
    "owed": "select sum(case e.kind when 'delivery' then e.amount else -e.amount end) from stock.supplier_entries e join stock.suppliers s on s.id = e.supplier_id"
    " where e.outlet_id = :outlet and :about in ('', s.name)",
}
NUMBERS = {
    "bills": f"select count(*) from ({GOOD}) g",  # noqa: S608
    "covers": f"select sum(greatest(guests, 1)) from ({GOOD}) g",  # noqa: S608
    "discounted_bills": f"select count(*) from ({GOOD}) g where discount > 0",  # noqa: S608
    "nc_bills": f"select count(*) from ({GOOD}) g where discount = subtotal",  # noqa: S608
    "cancelled": "select count(*) from billing.bills where outlet_id = :outlet and state = 'cancelled' and issued_on between :first and :last",
    "type_bills": f"select count(*) from ({GOOD}) g where kind = :about",  # noqa: S608
    "item_qty": f"select coalesce((select plates from ({LINES}) l where name = :about), 0)",  # noqa: S608
    "dish_count": f"select count(*) from ({LINES}) l",  # noqa: S608
    "stock_left": "select sum(quantity) / 1000.0 from stock.entries e join stock.items i on i.id = e.item_id where e.outlet_id = :outlet and i.name = :about",
}
# All that share the first place are right.
NAMES = {
    "top_item_qty": f"with l as ({LINES}) select name from l where plates = (select max(plates) from l)",  # noqa: S608
    "bottom_item_qty": f"with l as ({LINES}) select name from l where plates = (select min(plates) from l)",  # noqa: S608
    "top_item_sales": f"with l as ({LINES}) select name from l where amount = (select max(amount) from l)",  # noqa: S608
    "top_captain": f"with c as (select p.name, sum(g.total) as total from ({SOLD}) g join orders.orders o on o.id = g.order_id"  # noqa: S608
    " join identity.people p on p.id = o.captain_id group by 1) select name from c order by total desc limit 1",
}
PER_DAY = f"select business_day, sum(total) as total from (select business_day, total from ({SOLD}) s union all select business_day, -total from ({NOTES}) n) t group by 1"  # noqa: S608
IN_HINDI = {
    "Monday": ["somvar", "somwar", "सोमवार"], "Tuesday": ["mangalvar", "mangalwar", "मंगलवार"], "Wednesday": ["budhvar", "budhwar", "बुधवार"],
    "Thursday": ["guruvar", "guruwar", "गुरुवार"], "Friday": ["shukravar", "shukrawar", "शुक्रवार"],
    "Saturday": ["shanivar", "shaniwar", "शनिवार"], "Sunday": ["ravivar", "raviwar", "itwar", "रविवार"],
}  # fmt: skip


class Truth(NamedTuple):
    # Any of these words is right. Empty: it is a number.
    names: list[str]
    number: float = 0


async def truth_of(tx: Transaction, asked: Question, outlets: Mapping[str, UUID], today: date) -> Truth | None:
    """None if there is no single right answer, only a right way to look for it."""
    first, last = days_of(asked.days, today)
    outlet = outlets.get(asked.about) or next(iter(outlets.values()))
    values = {"outlet": outlet, "first": first, "last": last}
    if asked.truth in MONEY | NUMBERS:
        sql = (MONEY | NUMBERS)[asked.truth]
        found = float(await tx.value(sql, **values, **({"about": asked.about} if ":about" in sql else {})) or 0)
        return Truth([], found / 100 if asked.truth in MONEY else found)
    if asked.truth in NAMES:
        return Truth([row.name for row in await tx.all(NAMES[asked.truth], **values)])
    if asked.truth == "top_outlet":
        totals = {name: await tx.value(MONEY["total_billed"], **values | {"outlet": own}) for name, own in outlets.items()}  # fmt: skip
        return Truth([max(totals, key=lambda name: totals[name])])
    if asked.truth in ("best_weekday", "best_day_of_two"):
        rows = await tx.all(PER_DAY, **values)
        weekdays: dict[str, int] = {}
        for row in rows:
            name = calendar.day_name[row.business_day.weekday()]
            weekdays[name] = weekdays.get(name, 0) + row.total
        best = max(weekdays, key=lambda name: weekdays[name])
        return Truth([best, *IN_HINDI[best]])
    if asked.truth == "busiest_hour":
        hours = await tx.all(
            f"select extract(hour from finished_at at time zone 'Asia/Kolkata')::integer as hour, count(*) as bills from ({GOOD}) g group by 1 order by 2 desc, 1",  # noqa: S608
            **values,
        )
        return Truth([f"{row.hour % 12 or 12} {'am' if row.hour < 12 else 'pm'}" for row in hours if row.bills == hours[0].bills])  # fmt: skip
    return None


# ---------- what Kosh should look up
LOOK: dict[str, dict[str, str]] = {
    "avg_bill": {}, "net_sales": {}, "gross_sales": {}, "gst": {}, "cgst": {}, "bills": {}, "covers": {}, "total_billed": {},
    "top_outlet": {"outlet": "all"}, "best_weekday": {}, "best_day_of_two": {}, "busiest_hour": {"what": "hours"},
    "discounts": {"what": "given-away"}, "discounted_bills": {"what": "given-away"}, "nc_bills": {"what": "given-away"}, "nc_value": {"what": "given-away"}, "cancelled": {"what": "given-away"},
    "received": {"what": "payments"}, "type_bills": {"what": "kinds"}, "type_sales": {"what": "kinds"}, "item_qty": {"what": "one-dish"}, "item_sales": {"what": "one-dish"},
    "top_item_qty": {"what": "dishes", "by": "number"}, "bottom_item_qty": {"what": "dishes", "by": "number", "order": "least"},
    "top_item_sales": {"what": "dishes"}, "dish_count": {"what": "dishes"}, "top_captain": {"what": "staff"}, "stock_left": {"what": "one-item"},
    "owed": {"what": "supplier-dues"}, "food-cost": {"what": "food-cost"},
}  # fmt: skip


def right_look_up(asked: Question) -> dict[str, Any] | None:
    """None if Kosh has to say that it does not know."""
    if asked.truth not in LOOK:
        return None
    days = {"last-saturday": ("last-weekday", "saturday"), "last-sunday": ("last-weekday", "sunday")}.get(asked.days, (asked.days or "today", ""))  # fmt: skip
    has_name = asked.truth in ("item_qty", "item_sales", "stock_left")
    return {
        "what": "sales", "when": days[0], "weekday": days[1], "first": "", "last": "", "outlet": "Baner" if asked.about == "Baner" else "",
        "name": asked.about if has_name else "", "order": "most", "by": "money", "from_hour": 0, "to_hour": 24,
    } | LOOK[asked.truth]  # fmt: skip


# ---------- is it right
def _numbers(text: str) -> list[float]:
    return [float(found.replace(",", "")) for found in re.findall(r"\d[\d,]*(?:\.\d+)?", text)]


HINGLISH = re.compile(r"(?i)\b(hai|hain|tha|thi|hua|hui|hue|ka|ki|ko|ke|ne|se|mein|nahi)\b")


def is_in(language: str, text: str) -> bool:
    if language == "hindi" or HINDI_LETTERS.search(text):
        return language == "hindi" and HINDI_LETTERS.search(text) is not None
    return (HINGLISH.search(text) is not None) == (language == "hinglish")


def is_right(asked: Question, truth: Truth | None, text: str, looked_up: Mapping[str, Any]) -> bool:
    """`looked_up` is what Gemini chose. The text is what the owner reads, and it has to be in the language of the question."""
    return is_in(asked.language, text) and has_truth(asked, truth, text, looked_up)


def has_truth(asked: Question, truth: Truth | None, text: str, looked_up: Mapping[str, Any]) -> bool:
    used = {each["what"] for each in looked_up["lookups"]}
    if asked.truth == "unknown":
        # It may show what the money went on, but it must not call that a profit.
        return bool(looked_up["cannot"]) or used <= {"spending"}
    if truth is None:
        return used == {asked.truth} and "%" in text
    if truth.names:
        return any(name.lower() in text.lower() for name in truth.names)
    if truth.number == 0:
        # "No bills yet" has no number. Then the right look-up is what counts.
        wanted = right_look_up(asked)
        used_on = {(each["what"], each["when"]) for each in looked_up["lookups"]}
        return wanted is not None and (wanted["what"], wanted["when"]) in used_on
    return any(abs(number - truth.number) < 1 for number in _numbers(text))
