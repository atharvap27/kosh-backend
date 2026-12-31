"""Attendance, the roster and pay in the Back office."""

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query

from kosh import staff
from kosh.api import team_shapes as shape
from kosh.api.access import may, office_right
from kosh.api.routing import changes, reads
from kosh.api.shapes import Person, TodayAtWork
from kosh.core import audit
from kosh.core.context import Context
from kosh.core.times import milliseconds
from kosh.counter import Here, here, team
from kosh.identity import owners
from kosh.staff import pay

router = APIRouter()
plans = office_right("roster.manage")
sees_pay = office_right("pay.see")
MONTH = r"^20\d\d-(0[1-9]|1[0-2])$"
type Month = Annotated[str, Path(pattern=MONTH)]


def _first(month: str) -> date:
    return date.fromisoformat(f"{month}-01")


async def persons(context: Context, place: Here, members: Sequence[team.Member]) -> dict[UUID, Person]:
    """By ID, with the pay only for those who may see it."""
    ids = [row.id for row in members]
    managers, today = await owners.managers(context), await team.today(context, place, ids)
    rates = await pay.rates(context, ids) if await may(context, "pay.see") else {}
    return {
        row.id: Person(
            id=row.id, name=row.name, role=row.title, mobile=row.mobile, outlet=place.outlet, joined_on=row.joined_on,
            opens_office=row.id in managers, monthly_pay=rates.get(row.id, (None, None))[0], overtime_pay=rates.get(row.id, (None, None))[1],
            today=TodayAtWork(mark=today[row.id].mark, since=today[row.id].came_at and milliseconds(today[row.id].came_at))
            if row.id in today
            else TodayAtWork(mark=None, since=None),
        )
        for row in members
    }  # fmt: skip


# ---------- attendance
@router.get("/office/attendance")
@reads(plans)
async def get_attendance(context: Context, month: Annotated[str, Query(pattern=MONTH)]) -> shape.AttendanceMonth:
    first, place = _first(month), await here(context)
    until = min(place.opening_day, staff.last_of(first))
    days = [first + timedelta(days=number) for number in range((until - first).days + 1)]
    members = [row for row in await team.members(context, place, first) if row.joined_on <= staff.last_of(first)]
    found = await persons(context, place, members)
    marks = await staff.attendance(context, list(found), first, until)
    return shape.AttendanceMonth(
        days=days,
        until=until,
        people=[
            shape.PersonDays(
                person=person,
                marks=[own[day].mark if day in own else None for day in days],
                paid_days=sum(pay.WORTH[row.mark] for row in own.values()) / 2,
            )
            for person in found.values()
            for own in [marks.get(person.id, {})]
        ],
    )


@router.put("/office/attendance", status_code=204)
@changes(plans)
async def mark_attendance(context: Context, body: shape.DayMarks) -> None:
    await team.mark(context, body.day, body.marks)


# ---------- the roster
@router.get("/office/rosters/{monday}")
@reads(plans)
async def get_roster(context: Context, monday: date) -> shape.RosterWeek:
    team.check_monday(monday)
    place = await here(context)
    found = await persons(context, place, await team.members(context, place))
    shifts = await staff.shifts(context, list(found), monday)
    return shape.RosterWeek(
        published=await staff.is_published(context, monday),
        people=[shape.PersonShifts(person=person, shifts=shifts[person.id]) for person in found.values()],
    )


@router.put("/office/shifts", status_code=204)
@changes(plans)
async def set_shift(context: Context, body: shape.ShiftChange) -> None:
    await team.set_shift(context, body.person, body.day, body.shift)


@router.post("/office/rosters/{monday}/copy", status_code=204)
@changes(plans)
async def copy_last_week(context: Context, monday: date) -> None:
    await team.copy_last_week(context, monday)


@router.post("/office/rosters/{monday}/publish", status_code=204)
@changes(plans)
async def publish_roster(context: Context, monday: date) -> None:
    await team.publish(context, monday)


# ---------- pay
@router.get("/office/pay/{month}")
@reads(sees_pay)
async def get_pay(context: Context, month: Month) -> shape.PayMonth:
    first, place = _first(month), await here(context)
    members, slips = await team.pay_of(context, first)
    found = await persons(context, place, members)
    approved = await staff.approved_at(context, first)
    return shape.PayMonth(
        lines=[
            shape.PayLine(
                person=found[slip.person].model_copy(
                    update={"role": slip.title, "monthly_pay": slip.monthly_pay, "overtime_pay": slip.overtime_pay}
                ),
                base=slip.base, days_paid=slip.half_days / 2, days_in_month=staff.last_of(first).day,
                overtime_hours=round(slip.overtime_minutes / 60, 2), overtime=slip.overtime, advance=slip.advance,
                advance_on=slip.advance_on, tips=slip.tips, tip_bills=slip.tip_bills, to_pay=slip.to_pay, paid=slip.is_paid,
                salary=shape.Salary.model_validate(slip, from_attributes=True) if slip.paid_on else None,
            )
            for slip in slips
        ],
        approved_at=approved and milliseconds(approved), restaurant=place.details.name,
        place=f"{place.details.outlet}, {place.details.city}",
        unmarked=[shape.UnmarkedDay(person=worker.id, name=worker.name, day=day) for worker, day in await team.unmarked(context, first)],
    )  # fmt: skip


@router.put("/office/pay/{month}/overtime", status_code=204)
@changes(sees_pay)
async def set_overtime(context: Context, month: Month, body: shape.OvertimeChange) -> None:
    await team.set_overtime(context, _first(month), body.person, body.minutes)


@router.post("/office/pay/{month}/approve", status_code=204)
@changes(sees_pay)
async def approve_pay(context: Context, month: Month) -> None:
    await team.approve_pay(context, _first(month))


@router.put("/office/pay/{month}/paid", status_code=204)
@changes(sees_pay)
async def mark_paid(context: Context, month: Month, body: shape.PaidPeople) -> None:
    salary = pay.Salary(**body.salary.model_dump()) if body.salary else None
    await team.mark_paid(context, _first(month), body.people, salary, paid=body.paid)


@router.put("/office/pay/{month}/days", status_code=204)
@changes(sees_pay)
async def decide_days(context: Context, month: Month, body: shape.DecidedDays) -> None:
    """Days that nobody marked, before the pay is approved. A day that someone marked meanwhile stays."""
    await team.fill_in(context, _first(month), [(each.person, each.day, each.mark) for each in body.days])


@router.post("/office/pay/{month}/exports", status_code=204)
@changes(sees_pay)
async def note_pay_export(context: Context, month: Month, body: shape.PayExport) -> None:
    after = {"month": staff.month_text(_first(month)), "format": body.format.replace("-", " ")}
    await audit.note(context, "pay.exported", after=dict(after))


@router.post("/office/pay/{month}/payslips/{person}/send", status_code=204)
@changes(sees_pay)
async def send_payslip(context: Context, month: Month, person: UUID) -> None:
    """Kosh writes the message down. It is not connected to WhatsApp yet."""
    await team.send_payslip(context, _first(month), person)


@router.post("/office/advances", status_code=204)
@changes(sees_pay)
async def give_advance(context: Context, body: shape.NewAdvance) -> None:
    await team.give_advance(context, body.person, body.amount)
