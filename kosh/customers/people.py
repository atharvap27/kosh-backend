"""Customers in the Back office: who they are, what they like, and the groups they are in.

Everything about visits and money comes from the bills each time, so there is nothing that can become wrong.
"""

import json
import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.core.words import money
from kosh.customers import GROUP, dues

LOOK_BACK_DAYS = 90
MOST_VISITS_SHOWN = 6
BIG_SPENDER = 300_000
MONTHS = [f"{date(2000, month, 1):%B}" for month in range(1, 13)]
PAID = "('paid', 'on-account', 'unpaid')"

# One line for each customer: with what they spent, what they had most often in a year, and when they come.
_EVERYONE = f"""
  with bills as (
    select b.id, b.customer_id, b.business_day as day, b.finished_at at time zone :zone as at
    from billing.bills b join customers.customers c on c.id = b.customer_id
    where c.archived_at is null and b.state in {PAID} and (cast(:only as uuid) is null or c.id = :only)
      and not exists (select from billing.credit_notes n where n.bill_id = b.id and n.kind = 'void')
  ), money as (
    select b.customer_id, sum(e.total)::bigint as spent,
      coalesce(sum(e.total) filter (where e.day >= date_trunc('month', cast(:today as date))), 0)::bigint as this_month
    from billing.sales_entries e join bills b on b.id = e.bill_id group by 1
  ), habits as (
    select customer_id, count(*) >= 3 and 2 * count(*) filter (
      where extract(isodow from at) < 6 and extract(hour from at) between 12 and 14) > count(*) as weekday_lunch
    from bills group by 1
  ), likes as (
    select distinct on (customer_id) customer_id, name from (
      select b.customer_id, l.name, count(distinct b.id) as times from bills b join billing.bill_lines l on l.bill_id = b.id
      where b.day > cast(:today as date) - 365 group by 1, 2 having count(distinct b.id) > 1) t
    order by customer_id, times desc, name
  )
  select c.id, c.mobile, c.name, c.note, c.visits, (c.last_visit_at at time zone :zone)::date as last_visit,
    least((c.created_at at time zone :zone)::date, v.first_day) as since, c.birth_day, c.birth_month, {GROUP} as group_name,
    coalesce(money.spent, 0) as spent, coalesce(money.this_month, 0) as this_month, v.ever as bills, likes.name as likes,
    coalesce(habits.weekday_lunch, false) as weekday_lunch,
    exists (select from customers.consents a where a.customer_id = c.id and a.ended_at is null) as agreed,
    (select coalesce(sum(p.points), 0) from customers.points_entries p where p.customer_id = c.id) as points
  from customers.customers c
    cross join lateral (select count(*) as ever, min(day) as first_day, count(*) filter (where day > current_date - 90) as recent
      from bills b where b.customer_id = c.id) v
    left join money on money.customer_id = c.id left join habits on habits.customer_id = c.id left join likes on likes.customer_id = c.id
  where c.archived_at is null and (cast(:only as uuid) is null or c.id = :only)
  order by c.last_visit_at desc nulls last, c.name, c.id
"""  # noqa: S608


async def everyone(context: Context, zone: str, today: date) -> Sequence[Row[Any]]:
    return await context.tx.all(_EVERYONE, zone=zone, today=today, only=None)


async def one(context: Context, customer: UUID, zone: str, today: date) -> Row[Any] | None:
    return await context.tx.one(_EVERYONE, zone=zone, today=today, only=customer)


async def owing(context: Context) -> Sequence[Row[Any]]:
    """Who pays later and has not paid yet, the most first: `bills` that are open, `since` when, and when they paid last."""
    return await context.tx.all(
        "with open as (select customer_id, order_id, sum(amount)::bigint as amount, min(business_day) as day from customers.due_entries"
        "  group by 1, 2 having sum(amount) > 0)"
        " select c.id, c.name, c.mobile, sum(o.amount)::bigint as amount, count(*) as bills, min(o.day) as since,"
        " (select max(d.business_day) from customers.due_entries d where d.customer_id = c.id and d.amount < 0) as last_paid"
        " from open o join customers.customers c on c.id = o.customer_id group by 1, 2, 3 order by 4 desc, 2"
    )


async def dues_by_month(context: Context, today: date) -> Sequence[Row[Any]]:
    """For six months: what went on accounts, what was paid of it, and what was still owed at the end of the month."""
    return await context.tx.all(
        "select m::date as month,"
        " coalesce(sum(d.amount) filter (where d.amount > 0 and d.business_day >= m), 0)::bigint as added,"
        " coalesce(-sum(d.amount) filter (where d.amount < 0 and d.business_day >= m), 0)::bigint as received,"
        " coalesce(sum(d.amount), 0)::bigint as owed"
        " from generate_series(date_trunc('month', cast(:today as date)) - interval '5 months', date_trunc('month', cast(:today as date)), '1 month') m"
        " left join customers.due_entries d on d.business_day < m + interval '1 month' group by 1 order by 1 desc",
        today=today,
    )


async def bills_of(context: Context, customer: UUID, today: date) -> Sequence[Row[Any]]:
    """The newest bills of the last 90 days: `day`, `place`, `dishes`, the dearest first, and what was paid in the end."""
    return await context.tx.all(
        "select b.business_day as day, b.place, (select sum(e.total)::bigint from billing.sales_entries e where e.bill_id = b.id) as amount,"  # noqa: S608
        " array(select l.name from billing.bill_lines l where l.bill_id = b.id group by 1 order by max(l.unit_price) desc, 1) as dishes"
        f" from billing.bills b where b.customer_id = :id and b.state in {PAID} and b.business_day > :since"
        " order by b.finished_at desc limit :most",
        id=customer, since=today - timedelta(days=LOOK_BACK_DAYS), most=MOST_VISITS_SHOWN,
    )  # fmt: skip


async def favourites(context: Context, customer: UUID, today: date) -> Sequence[Row[Any]]:
    return await context.tx.all(
        "select l.name as dish, count(distinct b.id) as times from billing.bills b join billing.bill_lines l on l.bill_id = b.id"  # noqa: S608
        f" where b.customer_id = :id and b.state in {PAID} and b.business_day > :since group by 1 order by 2 desc, 1 limit 3",
        id=customer, since=today - timedelta(days=365),
    )  # fmt: skip


# ---------- birthdays
def birthday_text(day: int | None, month: int | None) -> str | None:
    """ "14 January" """
    return f"{day} {MONTHS[month - 1]}" if day and month else None


def birthday(text: str) -> tuple[int, int] | None:
    """Day and month from "14 January", "14-Jan-1990", "14/01/1990", "14.1." or "1990-01-14". India writes the day first."""
    words = re.findall(r"[a-z]+|\d+", text.lower())
    if len(words) >= 2 and len(words[0]) == 4 and words[0].isdecimal():
        words = [words[2], words[1]] if len(words) > 2 else []
    if len(words) < 2:
        return None
    day, month = words[:2]
    if day.isalpha():
        day, month = month, day
    if month.isalpha():
        number = next((place for place, name in enumerate(MONTHS, 1) if len(month) > 2 and name.lower().startswith(month)), 0)  # fmt: skip
    else:
        number = int(month)
    try:
        # 2000 had a 29 February.
        date(2000, number, int(day))
    except ValueError:
        return None
    return int(day), number


def _birthday(text: str | None) -> tuple[int | None, int | None]:
    if not text:
        return None, None
    found = birthday(text)
    if found is None:
        raise refused("This birthday is not a date.")
    return found


# ---------- changing
async def save_new(
    context: Context, customer: UUID, mobile: str, name: str, birthday: str | None, note: str, *, agreed: bool
) -> None:
    twin = await context.tx.value(
        "select name from customers.customers where mobile = :mobile and archived_at is null", mobile=mobile
    )
    if twin is not None:
        raise refused(f"{twin} has this mobile number already.")
    day, month = _birthday(birthday)
    await context.tx.run(
        "insert into customers.customers (id, restaurant_id, mobile, name, note, birth_day, birth_month)"
        " values (:id, :restaurant, :mobile, :name, :note, :day, :month)",
        id=customer, restaurant=context.restaurant_id, mobile=mobile, name=name, note=note, day=day, month=month,
    )  # fmt: skip
    if agreed:
        await set_agreed(context, customer, agreed=True)


async def save(context: Context, customer: UUID, name: str, birthday: str | None, note: str) -> None:
    day, month = _birthday(birthday)
    await _change(context, customer, name=name, birth_day=day, birth_month=month, note=note)


async def save_note(context: Context, customer: UUID, note: str) -> None:
    await _change(context, customer, note=note)


async def _change(context: Context, customer: UUID, **values: object) -> None:
    changed = await context.tx.run(
        f"update customers.customers set {', '.join(f'{name} = :{name}' for name in values)}, version = version + 1"  # noqa: S608
        " where id = :id and archived_at is null",
        id=customer, **values,
    )  # fmt: skip
    if not changed:
        raise not_found("This customer")


async def set_agreed(context: Context, customer: UUID, *, agreed: bool, source: str = "office") -> None:
    """To offers on WhatsApp. Each yes stays written down with who, when and how, also after it was taken back."""
    if agreed:
        await context.tx.run(
            "insert into customers.consents (id, restaurant_id, customer_id, source, person_id)"
            " select :new, restaurant_id, id, :source, :person from customers.customers where id = :id and archived_at is null"
            " on conflict (customer_id, purpose) where ended_at is null do nothing",
            new=uuid7(), id=customer, source=source, person=context.person,
        )  # fmt: skip
    else:
        await context.tx.run(
            "update customers.consents set ended_at = now() where customer_id = :id and ended_at is null", id=customer
        )


async def remove(context: Context, customer: UUID) -> str | None:
    """Everything that says who they are goes. Returns the mobile number, for others that kept it."""
    row = await context.tx.one(
        "select mobile from customers.customers where id = :id and archived_at is null for update", id=customer
    )
    if row is None:
        return None
    owed = sum(due.amount for due in await dues(context, customer))
    if owed:
        raise refused(f"This customer still owes {money(owed)}. Take the money first.")
    if await context.tx.value(
        "select 1 from orders.orders where customer_id = :id and state = 'open' limit 1", id=customer
    ):
        raise refused("This customer has an open bill. Finish it first.")
    await set_agreed(context, customer, agreed=False)
    await context.tx.run(
        "update customers.customers set archived_at = now(), mobile = null, name = 'Guest', note = '', birth_day = null,"
        " birth_month = null, version = version + 1 where id = :id",
        id=customer,
    )  # fmt: skip
    await audit.note(context, "customer.removed", subject=customer)
    mobile: str = row.mobile
    return mobile


# ---------- groups
class Group(NamedTuple):
    id: str
    name: str
    rule: dict[str, Any]
    people: list[Row[Any]]
    is_own: bool


async def groups(context: Context, zone: str, today: date) -> list[Group]:
    all_people = await everyone(context, zone, today)
    next_month = today.month % 12 + 1
    fixed = [
        ("regulars", "Regulars", [each for each in all_people if each.group_name == "Regular"]),
        ("away", "Not seen lately", [each for each in all_people if each.group_name == "Not seen lately"]),
        ("new", "New", [each for each in all_people if each.group_name == "New"]),
        ("big-spenders", "Big spenders", [each for each in all_people if average(each) > BIG_SPENDER]),
        ("birthdays", f"Birthdays in {MONTHS[next_month - 1]}", [each for each in all_people if each.birth_month == next_month]),
        ("weekday-lunch", "Weekday lunch", [each for each in all_people if each.weekday_lunch]),
    ]  # fmt: skip
    own = await context.tx.all("select id, name, rule from customers.customer_groups order by created_at, id")
    return [
        *(Group(name_id, name, {}, people, False) for name_id, name, people in fixed),
        *(
            Group(str(row.id), row.name, row.rule, [each for each in all_people if _matches(each, row.rule, today)], True)
            for row in own
        ),
    ]  # fmt: skip


async def count_matching(context: Context, rule: dict[str, Any], zone: str, today: date) -> int:
    return sum(_matches(each, rule, today) for each in await everyone(context, zone, today))


def average(person: Row[Any]) -> int:
    # Some visits may be older than Kosh. Those have no bills.
    return person.spent // person.bills if person.bills else 0


def _matches(person: Row[Any], rule: dict[str, Any], today: date) -> bool:
    match rule["kind"]:
        case "likes":
            return bool(person.likes == rule["dish"])
        case "visits":
            return bool(person.visits >= rule["value"])
        case "away":
            return person.last_visit is not None and (today - person.last_visit).days >= rule["value"]
        case _:
            return bool(person.bills > 0 and average(person) >= rule["value"] * 100)


async def add_group(context: Context, group: UUID, name: str, rule: dict[str, Any]) -> None:
    added = await context.tx.run(
        "insert into customers.customer_groups (id, restaurant_id, name, rule)"
        " values (:id, :restaurant, :name, cast(:rule as jsonb)) on conflict (restaurant_id, name) do nothing",
        id=group, restaurant=context.restaurant_id, name=name, rule=json.dumps(rule),
    )  # fmt: skip
    if not added:
        raise refused("You have a group with this name.")


async def remove_group(context: Context, group: UUID) -> None:
    await context.tx.run("delete from customers.customer_groups where id = :id", id=group)


# ---------- points
async def points_since(context: Context, start: datetime) -> Row[Any]:
    """`given`, `used`, and how many `guests` used some."""
    row = await context.tx.one(
        "select coalesce(sum(points) filter (where kind = 'earned'), 0)::bigint as given,"
        " coalesce(-sum(points) filter (where kind = 'used'), 0)::bigint as used,"
        " count(distinct customer_id) filter (where kind = 'used') as guests"
        " from customers.points_entries where at >= :start",
        start=start,
    )
    if row is None:
        raise RuntimeError("Adding up always gives a row")
    return row


async def save_loyalty(
    context: Context, *, is_on: bool, paise_for_point: int, points_for_rupee: int, least_points: int, months: int | None
) -> None:
    values = {"is_on": is_on, "paise_for_point": paise_for_point, "points_for_rupee": points_for_rupee,
              "least_points": least_points, "expires_after_months": months}  # fmt: skip
    await context.tx.run(
        f"insert into customers.loyalty_programs (restaurant_id, {', '.join(values)}) values (:restaurant, {', '.join(f':{name}' for name in values)})"  # noqa: S608
        f" on conflict (restaurant_id) do update set {', '.join(f'{name} = excluded.{name}' for name in values)},"
        " version = loyalty_programs.version + 1",
        restaurant=context.restaurant_id, **values,
    )  # fmt: skip
    await audit.note(context, "settings.changed", after={"loyalty": is_on})
