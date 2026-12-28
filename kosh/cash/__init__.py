"""The business day and the cash drawer of each till."""

import json
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid7
from zoneinfo import ZoneInfo

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found

USUAL_END = time(5)
LATE = time(3)
NOON = time(12)


# ---------- which day it is
def day_ends(chosen: time | None, hours: list[tuple[time, time]]) -> time:
    """5 am, or two hours after closing if the restaurant closes later than 3 am. The owner may choose another time."""
    if chosen is not None:
        return chosen
    after_midnight = [closes for opens, closes in hours if closes <= opens]
    latest = max(after_midnight, default=time(0))
    return time(min(latest.hour + 2, 23), latest.minute) if latest > LATE else USUAL_END


def day_at(at: datetime, zone: str, ends: time) -> date:
    """A sale at 1 am counts for last night."""
    local = at.astimezone(ZoneInfo(zone))
    return (local - timedelta(hours=ends.hour, minutes=ends.minute)).date()


def start_of(day: date, zone: str, ends: time) -> datetime:
    return datetime.combine(day, ends, ZoneInfo(zone))


async def last_closed(context: Context, outlet: UUID) -> date | None:
    day: date | None = await context.tx.value(
        "select max(day) from cash.business_days where outlet_id = :outlet and closed_at is not null", outlet=outlet
    )
    return day


async def ensure_day(context: Context, outlet: UUID, day: date, *, opened: bool = False) -> None:
    await context.tx.run(
        "insert into cash.business_days (id, restaurant_id, outlet_id, day, opened_at)"
        " values (:id, :restaurant, :outlet, :day, case when :opened then now() end)"
        " on conflict (outlet_id, day) do update set opened_at = coalesce(business_days.opened_at, excluded.opened_at)",
        id=uuid7(), restaurant=context.restaurant_id, outlet=outlet, day=day, opened=opened,
    )  # fmt: skip


async def day_row(context: Context, outlet: UUID, day: date, *, lock: bool = False) -> Row[Any] | None:
    return await context.tx.one(
        f"select * from cash.business_days where outlet_id = :outlet and day = :day{' for update' if lock else ''}",  # noqa: S608
        outlet=outlet, day=day,
    )  # fmt: skip


async def oldest_open(context: Context, outlet: UUID) -> date | None:
    """A day that nobody closed waits until its cash is counted."""
    day: date | None = await context.tx.value(
        "select min(day) from cash.business_days where outlet_id = :outlet and closed_at is null", outlet=outlet
    )
    return day


async def approve_open_orders(context: Context, day_id: UUID, approval: UUID | None) -> None:
    """Without an approval, whoever closes the day may decide this themselves."""
    await context.tx.run(
        "update cash.business_days set open_orders_ok_at = now(), open_orders_approval_id = :approval where id = :id",
        id=day_id, approval=approval,
    )  # fmt: skip


async def mark_closed(context: Context, day_id: UUID) -> None:
    await context.tx.run("update cash.business_days set closed_at = now() where id = :id", id=day_id)


# ---------- counting
async def count_of(context: Context, day_id: UUID, till: UUID, opening: int) -> Row[Any]:
    """The count of one till, with its notes and coins as {rupees: pieces}. It starts with the first look."""
    await context.tx.run(
        "insert into cash.cash_counts (id, restaurant_id, business_day_id, device_id, opening)"
        " values (:id, :restaurant, :day, :till, :opening) on conflict (business_day_id, device_id) do nothing",
        id=uuid7(), restaurant=context.restaurant_id, day=day_id, till=till, opening=opening,
    )  # fmt: skip
    row = await context.tx.one(
        "select c.id, c.opening, c.reason, c.note, c.allowed_person_id, coalesce((select jsonb_object_agg(n.value, n.pieces) from cash.cash_count_notes n"
        " where n.count_id = c.id), '{}') as notes from cash.cash_counts c where c.business_day_id = :day and c.device_id = :till",
        day=day_id, till=till,
    )  # fmt: skip
    if row is None:
        raise RuntimeError("The count was just made")
    return row


async def change_opening(context: Context, outlet: UUID, opening: int) -> None:
    """For the day that is open, where nobody has counted a note yet."""
    await context.tx.run(
        "update cash.cash_counts c set opening = :opening from cash.business_days d where d.id = c.business_day_id"
        " and d.outlet_id = :outlet and d.closed_at is null"
        " and not exists (select from cash.cash_count_notes n where n.count_id = c.id and n.pieces > 0)",
        outlet=outlet, opening=opening,
    )  # fmt: skip


async def allow(context: Context, count: UUID, person: UUID, approval: UUID | None) -> None:
    """A manager lets this person close the day at this till."""
    await context.tx.run(
        "update cash.cash_counts set allowed_person_id = :person, allowed_approval_id = :approval where id = :id",
        id=count, person=person, approval=approval,
    )  # fmt: skip


def counted(notes: dict[str, int]) -> int:
    return sum(int(value) * pieces * 100 for value, pieces in notes.items())


async def save_pieces(context: Context, count: UUID, value: int, pieces: int) -> None:
    await context.tx.run(
        "insert into cash.cash_count_notes (restaurant_id, count_id, value, pieces) values (:restaurant, :count, :value, :pieces)"
        " on conflict (count_id, value) do update set pieces = excluded.pieces",
        restaurant=context.restaurant_id, count=count, value=value, pieces=pieces,
    )  # fmt: skip


async def save_reason(context: Context, count: UUID, reason: str, note: str) -> None:
    await context.tx.run(
        "update cash.cash_counts set reason = :reason, note = :note where id = :id", id=count, reason=reason, note=note
    )


async def finish_count(context: Context, count: UUID, expected: int, in_drawer: int) -> None:
    await context.tx.run(
        "update cash.cash_counts set expected = :expected, counted = :counted where id = :id",
        id=count, expected=expected, counted=in_drawer,
    )  # fmt: skip


async def tills_that_counted(context: Context, day_id: UUID) -> set[UUID]:
    rows = await context.tx.all(
        "select device_id from cash.cash_counts c where business_day_id = :day"
        " and exists (select from cash.cash_count_notes n where n.count_id = c.id)",
        day=day_id,
    )
    return {row.device_id for row in rows}


# ---------- cash that left the drawer
async def pay_out(context: Context, till: UUID, day: date, amount: int, what_for: str, note: str) -> UUID:
    movement = uuid7()
    await context.tx.run(
        "insert into cash.cash_movements (id, restaurant_id, outlet_id, business_day, device_id, kind, amount, what_for, note, person_id)"
        " values (:id, :restaurant, :outlet, :day, :till, 'paid-out', :amount, :what_for, :note, :person)",
        id=movement, restaurant=context.restaurant_id, outlet=context.outlet, day=day, till=till, amount=amount,
        what_for=what_for, note=note, person=context.person,
    )  # fmt: skip
    return movement


async def paid_out(context: Context, till: UUID, day: date) -> list[Row[Any]]:
    return list(await context.tx.all(
        "select amount, what_for from cash.cash_movements where device_id = :till and business_day = :day order by at",
        till=till, day=day,
    ))  # fmt: skip


async def tills_that_paid_out(context: Context, outlet: UUID, day: date) -> set[UUID]:
    rows = await context.tx.all(
        "select distinct device_id from cash.cash_movements where outlet_id = :outlet and business_day = :day",
        outlet=outlet, day=day,
    )  # fmt: skip
    return {row.device_id for row in rows}


# ---------- the Z report
async def next_report_number(context: Context, outlet: UUID) -> int:
    number: int = await context.tx.value(
        "select coalesce(max(number), 0) + 1 from cash.day_reports where outlet_id = :outlet", outlet=outlet
    )
    return number


async def save_report(
    context: Context,
    outlet: UUID,
    day: date,
    number: int,
    sales: int,
    report: dict[str, Any],
    approval: UUID | None,
    at: datetime,
) -> UUID:
    report_id = uuid7()
    await context.tx.run(
        "insert into cash.day_reports (id, restaurant_id, outlet_id, day, number, closed_at, closed_by, approval_id, sales, report)"
        " values (:id, :restaurant, :outlet, :day, :number, :at, :person, :approval, :sales, cast(:report as jsonb))",
        id=report_id, restaurant=context.restaurant_id, outlet=outlet, day=day, number=number, at=at, person=context.person,
        approval=approval, sales=sales, report=json.dumps(report),
    )  # fmt: skip
    return report_id


async def report_of(
    context: Context, outlet: UUID, *, day: date | None = None, number: int | None = None
) -> Row[Any] | None:
    return await context.tx.one(
        "select id, day, number, report from cash.day_reports where outlet_id = :outlet"
        " and (day = cast(:day as date) or number = cast(:number as integer))",
        outlet=outlet, day=day, number=number,
    )  # fmt: skip


async def report_by_id(context: Context, report: UUID) -> Row[Any]:
    row = await context.tx.one("select id, day, number, report from cash.day_reports where id = :id", id=report)
    if row is None:
        raise not_found("This report")
    return row


async def reports_between(context: Context, outlet: UUID, first: date, last: date) -> dict[date, Row[Any]]:
    """The Z reports of these days, with who closed each day."""
    rows = await context.tx.all(
        "select r.id, r.day, r.number, r.closed_at, r.report, p.name as by from cash.day_reports r join identity.people p on p.id = r.closed_by"
        " where r.outlet_id = :outlet and r.day between :first and :last",
        outlet=outlet, first=first, last=last,
    )  # fmt: skip
    return {row.day: row for row in rows}


def why_different(report: Row[Any]) -> str:
    """What each till wrote about missing or extra cash."""
    said = [
        ": ".join(filter(None, (till["reason"], till["note"])))
        for till in report.report["details"]["tills"]
        if till["counted"] != till["expected"]
    ]
    return ". ".join(filter(None, said))
