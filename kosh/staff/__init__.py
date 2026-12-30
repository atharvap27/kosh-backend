"""When people work: attendance and the roster. Who works where is told by the caller."""

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import refused

type Mark = Literal["present", "half", "leave", "absent", "off"]
type Shift = Literal["day", "evening", "off"]
WEEK = timedelta(days=7)


def month_text(month: date) -> str:
    return f"{month:%B %Y}"


def next_month(month: date) -> date:
    return (month.replace(day=1) + timedelta(days=32)).replace(day=1)


def last_of(month: date) -> date:
    return next_month(month) - timedelta(days=1)


# ---------- attendance
async def attendance(
    context: Context, people: Iterable[UUID], first: date, last: date
) -> dict[UUID, dict[date, Row[Any]]]:
    """By person and day: `mark` and `came_at`. A day that nobody marked is missing."""
    rows = await context.tx.all(
        "select person_id, day, mark, came_at from staff.attendance"
        " where person_id = any(:people) and day between :first and :last",
        people=list(people), first=first, last=last,
    )  # fmt: skip
    found: dict[UUID, dict[date, Row[Any]]] = {}
    for row in rows:
        found.setdefault(row.person_id, {})[row.day] = row
    return found


async def came_in(context: Context, person: UUID, day: date, at: datetime) -> bool:
    """The first sign-in of a day means that someone is there, unless a manager marked something else."""
    return bool(
        await context.tx.run(
            "insert into staff.attendance (restaurant_id, person_id, day, outlet_id, mark, came_at)"
            " values (:restaurant, :person, :day, :outlet, 'present', :at)"
            " on conflict (person_id, day) do update set came_at = excluded.came_at where attendance.came_at is null",
            restaurant=context.restaurant_id, person=person, day=day, outlet=context.outlet_id, at=at,
        )
    )  # fmt: skip


async def mark(context: Context, day: date, marks: Mapping[UUID, Mark]) -> None:
    if await approved_at(context, day):
        raise refused(f"Pay for {month_text(day)} is approved, so its days are locked.")
    await context.tx.run_each(
        "insert into staff.attendance (restaurant_id, person_id, day, outlet_id, mark, marked_by)"
        " values (:restaurant, :person, :day, :outlet, :mark, :by)"
        " on conflict (person_id, day) do update set mark = excluded.mark, marked_by = excluded.marked_by"
        " where attendance.mark <> excluded.mark",
        [
            {"restaurant": context.restaurant_id, "person": person, "day": day, "outlet": context.outlet_id, "mark": wanted, "by": context.person}
            for person, wanted in sorted(marks.items())
        ],
    )  # fmt: skip


async def fill_in(context: Context, marks: Sequence[tuple[UUID, date, Mark]]) -> int:
    """Only days that nobody marked. What someone marked meanwhile stays. The answer is how many days were filled in."""
    return sum(
        [
            await context.tx.run(
                "insert into staff.attendance (restaurant_id, person_id, day, outlet_id, mark, marked_by)"
                " values (:restaurant, :person, :day, :outlet, :mark, :by) on conflict do nothing",
                restaurant=context.restaurant_id, person=person, day=day, outlet=context.outlet_id, mark=mark, by=context.person,
            )
            for person, day, mark in marks
        ]
    )  # fmt: skip


async def approved_at(context: Context, month: date) -> datetime | None:
    at: datetime | None = await context.tx.value(
        "select approved_at from staff.pay_months where outlet_id = :outlet and month = :month",
        outlet=context.outlet_id, month=month.replace(day=1),
    )  # fmt: skip
    return at


# ---------- the roster
async def shifts(context: Context, people: Sequence[UUID], monday: date) -> dict[UUID, list[Shift]]:
    """Seven shifts for each person. Who is not planned is off."""
    rows = await context.tx.all(
        "select person_id, day, shift from staff.shifts_planned where person_id = any(:people) and day >= :monday and day < :next",
        people=list(people), monday=monday, next=monday + WEEK,
    )  # fmt: skip
    planned: dict[UUID, list[Shift]] = {person: ["off"] * 7 for person in people}
    for row in rows:
        planned[row.person_id][(row.day - monday).days] = row.shift
    return planned


async def plan(context: Context, monday: date, wanted: Mapping[UUID, Mapping[date, Shift]]) -> None:
    """Changes shifts of one week, which then has to be published again."""
    await context.tx.run_each(
        "insert into staff.shifts_planned (restaurant_id, person_id, day, outlet_id, shift)"
        " values (:restaurant, :person, :day, :outlet, :shift)"
        " on conflict (person_id, day) do update set shift = excluded.shift, outlet_id = excluded.outlet_id",
        [
            {"restaurant": context.restaurant_id, "person": person, "day": day, "outlet": context.outlet_id, "shift": shift}
            for person, days in sorted(wanted.items())
            for day, shift in sorted(days.items())
        ],
    )  # fmt: skip
    await context.tx.run(
        "update staff.roster_weeks set published_at = null, published_by = null where outlet_id = :outlet and monday = :monday",
        outlet=context.outlet_id, monday=monday,
    )  # fmt: skip


async def is_published(context: Context, monday: date) -> bool:
    return bool(
        await context.tx.value(
            "select published_at is not null from staff.roster_weeks where outlet_id = :outlet and monday = :monday",
            outlet=context.outlet_id, monday=monday,
        )
    )  # fmt: skip


async def publish(context: Context, monday: date) -> bool:
    """False if it was published already."""
    return bool(
        await context.tx.run(
            "insert into staff.roster_weeks (restaurant_id, outlet_id, monday, published_at, published_by)"
            " values (:restaurant, :outlet, :monday, now(), :by) on conflict (outlet_id, monday) do update"
            " set published_at = excluded.published_at, published_by = excluded.published_by where roster_weeks.published_at is null",
            restaurant=context.restaurant_id, outlet=context.outlet_id, monday=monday, by=context.person,
        )
    )  # fmt: skip
