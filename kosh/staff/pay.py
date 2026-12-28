"""What people earn in a month: their pay for the days that count, and overtime, less what they took in advance.

While a month is open, its pay follows the attendance. Once it is approved, only its payslips count.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh import staff
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.staff import last_of, month_text, next_month

RUPEE = 100
# In half days. Weekly offs and leave are paid.
WORTH = {"present": 2, "leave": 2, "off": 2, "half": 1, "absent": 0}


@dataclass(frozen=True)
class Worker:
    id: UUID
    name: str
    title: str
    joined_on: date
    # Null while they work here.
    left_on: date | None = None


@dataclass(frozen=True)
class Slip:
    person: UUID
    title: str
    # None if nobody entered it yet.
    monthly_pay: int | None
    overtime_pay: int
    half_days: int
    overtime_minutes: int
    base: int
    overtime: int
    advance: int
    advance_on: date | None
    is_paid: bool = False

    @property
    def to_pay(self) -> int:
        return self.base + self.overtime - self.advance


def half_up(amount: int, parts: int) -> int:
    return (2 * amount + parts) // (2 * parts)


def half_days(worker: Worker, marks: Mapping[date, Row[Any]], first: date, last: date) -> int:
    """Days that nobody marked count as worked, from the day someone joined until they left."""
    total = 0
    for number in range((last - first).days + 1):
        day = first + timedelta(days=number)
        if worker.left_on and day > worker.left_on:
            break
        if day in marks:
            total += WORTH[marks[day].mark]
        elif day >= worker.joined_on:
            total += WORTH["present"]
    return total


# ---------- what someone earns
async def rates(context: Context, people: Sequence[UUID]) -> dict[UUID, tuple[int, int]]:
    """The pay for a month, and for an hour of overtime. Those without pay are missing."""
    rows = await context.tx.all(
        "select person_id, monthly_pay, overtime_pay from staff.employments where person_id = any(:people)",
        people=list(people),
    )
    return {row.person_id: (row.monthly_pay, row.overtime_pay) for row in rows}


async def set_rates(context: Context, person: UUID, monthly_pay: int, overtime_pay: int) -> bool:
    """Whether anything changed."""
    return bool(
        await context.tx.run(
            "insert into staff.employments (person_id, restaurant_id, monthly_pay, overtime_pay)"
            " values (:person, :restaurant, :monthly, :overtime) on conflict (person_id) do update"
            " set monthly_pay = excluded.monthly_pay, overtime_pay = excluded.overtime_pay"
            " where (employments.monthly_pay, employments.overtime_pay) <> (excluded.monthly_pay, excluded.overtime_pay)",
            person=person, restaurant=context.restaurant_id, monthly=monthly_pay, overtime=overtime_pay,
        )
    )  # fmt: skip


# ---------- a month
async def slips(context: Context, workers: Sequence[Worker], month: date, today: date) -> list[Slip]:
    """An approved month as it was approved, and an open one as it is until now."""
    if await staff.approved_at(context, month):
        return await _approved(context, month)
    return await _earned(context, workers, month, min(today, last_of(month)))


async def _approved(context: Context, month: date) -> list[Slip]:
    rows = await context.tx.all(
        "select person_id as person, p.title, monthly_pay, overtime_pay, half_days, overtime_minutes, base, overtime, advance, advance_on,"
        " paid_at is not null as is_paid from staff.payslips p join identity.people x on x.id = p.person_id"
        " where p.outlet_id = :outlet and p.month = :month order by x.created_at, x.id",
        outlet=context.outlet_id, month=month,
    )  # fmt: skip
    return [Slip(**row._asdict()) for row in rows]


async def _earned(context: Context, workers: Sequence[Worker], month: date, until: date) -> list[Slip]:
    people = [worker.id for worker in workers]
    marks = await staff.attendance(context, people, month, until)
    known = await rates(context, people)
    asked = {"people": people, "month": month, "last": last_of(month)}
    paid_elsewhere = {
        row.person_id
        for row in await context.tx.all(
            "select person_id from staff.payslips where person_id = any(:people) and month = :month",
            people=people, month=month,
        )
    }  # fmt: skip
    minutes = {
        row.person_id: row.minutes
        for row in await context.tx.all(
            "select person_id, minutes from staff.overtime where person_id = any(:people) and month = :month",
            people=people, month=month,
        )
    }  # fmt: skip
    advances = {
        row.person_id: row
        for row in await context.tx.all(
            "select person_id, sum(amount)::bigint as amount, min(day) as day from staff.advances"
            " where person_id = any(:people) and day between :month and :last group by 1",
            **asked,
        )
    }
    result = []
    for worker in workers:
        days = half_days(worker, marks.get(worker.id, {}), month, until)
        advance = advances.get(worker.id)
        if worker.id in paid_elsewhere or not (days or advance or worker.joined_on <= until):
            continue
        monthly, hourly = known.get(worker.id, (None, 0))
        overtime_minutes = minutes.get(worker.id, 0)
        base = half_up((monthly or 0) * days, 2 * last_of(month).day * RUPEE) * RUPEE
        overtime = half_up(overtime_minutes * hourly, 60 * RUPEE) * RUPEE
        result.append(
            Slip(
                worker.id, worker.title, monthly, hourly, days, overtime_minutes, base, overtime,
                min(advance.amount, base + overtime) if advance else 0, advance.day if advance else None,
            )
        )  # fmt: skip
    return result


async def approve(context: Context, workers: Sequence[Worker], month: date, today: date) -> list[Slip] | None:
    """Locks the month. None if it was approved already."""
    if last_of(month) >= today:
        raise refused(f"{month_text(month)} is not over yet.")
    is_first = await context.tx.run(
        "insert into staff.pay_months (restaurant_id, outlet_id, month, approved_by) values (:restaurant, :outlet, :month, :by)"
        " on conflict do nothing",
        restaurant=context.restaurant_id, outlet=context.outlet_id, month=month, by=context.person,
    )  # fmt: skip
    if not is_first:
        return None
    earned = await _earned(context, workers, month, last_of(month))
    if not earned:
        raise refused(f"Nobody worked here in {month_text(month)}.")
    names = {worker.id: worker.name for worker in workers}
    if unknown := [names[slip.person] for slip in earned if slip.monthly_pay is None]:
        raise refused(f"Enter the monthly pay of {' and '.join(unknown[:2])} first. It is under People, Edit.")
    await context.tx.run_each(
        "insert into staff.payslips (restaurant_id, person_id, month, outlet_id, title, monthly_pay, overtime_pay, half_days,"
        " overtime_minutes, base, overtime, advance, advance_on, to_pay) values (:restaurant, :person, :month, :outlet, :title,"
        " :monthly_pay, :overtime_pay, :half_days, :overtime_minutes, :base, :overtime, :advance, :advance_on, :to_pay)",
        [
            {**vars(slip), "to_pay": slip.to_pay, "month": month, "restaurant": context.restaurant_id, "outlet": context.outlet_id}
            for slip in earned
        ],
    )  # fmt: skip
    for slip in earned:
        await _carry(context, slip, month)
    return earned


async def _carry(context: Context, slip: Slip, month: date) -> None:
    """What someone still owes from an advance comes off the next month that is open."""
    taken = await context.tx.value(
        "select coalesce(sum(amount), 0)::bigint from staff.advances where person_id = :person and day between :month and :last",
        person=slip.person, month=month, last=last_of(month),
    )  # fmt: skip
    if taken <= slip.advance:
        return
    last_paid = await context.tx.value("select max(month) from staff.payslips where person_id = :id", id=slip.person)
    await _write_advance(context, slip.person, "carried", taken - slip.advance, next_month(last_paid))


async def _write_advance(
    context: Context, person: UUID, kind: Literal["given", "carried"], amount: int, day: date
) -> None:
    await context.tx.run(
        "insert into staff.advances (id, restaurant_id, person_id, kind, amount, day, given_by)"
        " values (:id, :restaurant, :person, :kind, :amount, :day, :by)",
        id=uuid7(), restaurant=context.restaurant_id, person=person, kind=kind, amount=amount, day=day, by=context.person,
    )  # fmt: skip


async def give_advance(context: Context, person: UUID, amount: int, day: date) -> None:
    monthly = (await rates(context, [person])).get(person, (0, 0))[0]
    if amount > monthly:
        raise refused("This is more than a month's pay.")
    await _write_advance(context, person, "given", amount, day)


async def set_overtime(context: Context, person: UUID, month: date, minutes: int) -> bool:
    """The hours of the whole month, in place of those that were there. Whether anything changed."""
    if await staff.approved_at(context, month):
        raise refused(f"Pay for {month_text(month)} is approved, so its overtime is locked.")
    return bool(
        await context.tx.run(
            "insert into staff.overtime (restaurant_id, person_id, month, minutes) values (:restaurant, :person, :month, :minutes)"
            " on conflict (person_id, month) do update set minutes = excluded.minutes where overtime.minutes <> excluded.minutes",
            restaurant=context.restaurant_id, person=person, month=month, minutes=minutes,
        )
    )  # fmt: skip


async def mark_paid(context: Context, month: date, people: Sequence[UUID], *, paid: bool) -> list[UUID]:
    """Whose payslip changed."""
    asked = {"outlet": context.outlet_id, "month": month, "people": list(people)}
    mine = "outlet_id = :outlet and month = :month and person_id = any(:people)"
    if await context.tx.value(f"select count(*) from staff.payslips where {mine}", **asked) != len(set(people)):  # noqa: S608
        raise not_found("Approved pay for this month")
    rows = await context.tx.all(
        f"update staff.payslips set paid_at = case when :paid then now() end where {mine}"  # noqa: S608
        " and (paid_at is not null) <> :paid returning person_id",
        paid=paid,
        **asked,
    )
    return [row.person_id for row in rows]


async def cost(context: Context, workers: Sequence[Worker], first: date, last: date) -> int | None:
    """What the people of an outlet cost on these days. None if nobody's pay is known."""
    if not await rates(context, [worker.id for worker in workers]):
        return None
    total, month = 0, first.replace(day=1)
    while month <= last:
        start, end = max(first, month), min(last, last_of(month))
        whole = {slip.person: slip for slip in await slips(context, workers, month, end)}
        marks = await staff.attendance(context, list(whole), start, end)
        for worker in workers:
            if slip := whole.get(worker.id):
                days = half_days(worker, marks.get(worker.id, {}), start, end)
                total += half_up((slip.monthly_pay or 0) * days, 2 * last_of(month).day)
                # Nobody writes down on which day the overtime was.
                total += half_up(slip.overtime * ((end - start).days + 1), (end - month).days + 1)
        month = next_month(month)
    return total
