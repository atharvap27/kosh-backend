"""The team at an outlet: who came to work, who works when, and what they are paid."""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Row

from kosh import messaging, staff
from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.core.words import money
from kosh.counter import Here, here
from kosh.identity import people
from kosh.staff import pay, salaries

SHIFTS = {"day": "11 am to 7 pm", "evening": "4 pm to 12 midnight", "off": "off"}
type Member = Row[Any]


async def members(
    context: Context, place: Here, since: date | None = None, also: Sequence[UUID] = ()
) -> Sequence[Member]:
    """Everyone who works here. With `since`, also those who left on that day or later."""
    return await people.team(context, place.outlet, place.zone, place.day_ends, since, also)


def workers(team: Sequence[Member]) -> list[pay.Worker]:
    return [pay.Worker(row.id, row.name, row.title, row.joined_on, row.left_on) for row in team]


async def _check_here(context: Context, place: Here, person: UUID) -> None:
    if person not in {row.id for row in await members(context, place)}:
        raise not_found("This person")


async def set_pay(context: Context, person: UUID, monthly_pay: int, overtime_pay: int) -> None:
    if await pay.set_rates(context, person, monthly_pay, overtime_pay):
        await audit.note(
            context, "person.pay", subject=person, after={"monthly": monthly_pay, "overtime": overtime_pay}
        )


async def set_salary_account(context: Context, person: UUID, wanted: salaries.SalaryAccount) -> None:
    if await salaries.save(context, person, wanted):
        await audit.note(context, "person.salary", subject=person, after={"way": wanted.way})


async def set_joined(context: Context, person: UUID, day: date) -> None:
    """Days before it are not paid. An approved month keeps its payslips."""
    place = await here(context)
    if day > place.opening_day:
        raise refused("This day is still to come.")
    row = next(row for row in await members(context, place, also=[person]) if row.id == person)
    if row.joined_on != day:
        await people.set_joined_on(context, person, day)
        await audit.note(context, "person.joined", subject=person, after={"day": f"{day.day} {day:%B %Y}"})


# ---------- attendance
async def came_in(context: Context, person: UUID) -> None:
    place = await here(context)
    if await staff.came_in(context, person, place.opening_day, place.at):
        context.changed("staff")


async def today(context: Context, place: Here, persons: Sequence[UUID]) -> dict[UUID, Row[Any]]:
    """`mark` and `came_at` of those whom somebody marked today, or who signed in."""
    found = await staff.attendance(context, persons, place.opening_day, place.opening_day)
    return {person: days[place.opening_day] for person, days in found.items()}


async def working(context: Context, persons: Sequence[UUID]) -> int:
    marks = await today(context, await here(context), persons)
    return sum(1 for row in marks.values() if row.came_at and row.mark in ("present", "half"))


async def mark(context: Context, day: date, marks: Mapping[UUID, staff.Mark]) -> None:
    place = await here(context)
    if day > place.opening_day:
        raise refused("This day is still to come.")
    if marks.keys() - {row.id for row in await members(context, place, day.replace(day=1))}:
        raise not_found("This person")
    await staff.mark(context, day, marks)
    await audit.note(context, "attendance.marked", after={"day": f"{day.day} {day:%b}"})
    context.changed("staff")


# ---------- the roster
def check_monday(day: date) -> None:
    if day.isoweekday() != 1:
        raise refused("A week starts on a Monday.")


async def set_shift(context: Context, person: UUID, day: date, shift: staff.Shift) -> None:
    await _check_here(context, await here(context), person)
    await staff.plan(context, day - timedelta(days=day.weekday()), {person: {day: shift}})
    context.changed("staff")


async def _coming_week(context: Context, monday: date) -> list[Member]:
    check_monday(monday)
    place = await here(context)
    if monday + staff.WEEK <= place.opening_day:
        raise refused("This week is over.")
    return list(await members(context, place))


async def copy_last_week(context: Context, monday: date) -> None:
    team = await _coming_week(context, monday)
    before = await staff.shifts(context, [row.id for row in team], monday - staff.WEEK)
    wanted = {
        person: {monday + timedelta(days=place): shift for place, shift in enumerate(shifts)}
        for person, shifts in before.items()
    }
    await staff.plan(context, monday, wanted)
    context.changed("staff")


async def publish(context: Context, monday: date) -> None:
    team = await _coming_week(context, monday)
    if not await staff.publish(context, monday):
        return
    details = (await here(context)).details
    for person, shifts in (await staff.shifts(context, [row.id for row in team], monday)).items():
        row = next(each for each in team if each.id == person)
        days = [
            f"{day:%a} {day.day} {day:%b}: {SHIFTS[shift]}"
            for place, shift in enumerate(shifts)
            if (day := monday + timedelta(days=place))
        ]
        await _write_to(context, "roster", row, "\n".join([f"your shifts at {details.name}, {details.outlet}:", *days]))
    context.changed("staff")


async def _write_to(context: Context, kind: Literal["roster", "payslip"], row: Member, text: str) -> None:
    if row.mobile:
        await messaging.write_down(context, kind, row.id, row.mobile, f"Namaste {row.name.split()[0]}, {text}")


# ---------- pay
async def pay_of(context: Context, month: date) -> tuple[Sequence[Member], list[pay.Slip]]:
    place = await here(context)
    team = await members(context, place, month)
    slips = await pay.slips(context, workers(team), month, place.opening_day)
    if {slip.person for slip in slips} - {row.id for row in team}:
        # Someone was paid here, and works at another outlet now.
        team = await members(context, place, month, [slip.person for slip in slips])
    return team, slips


async def unmarked(context: Context, month: date) -> list[tuple[pay.Worker, date]]:
    """Days that count as worked although nobody says so."""
    place = await here(context)
    return await pay.unmarked(context, workers(await members(context, place, month)), month, place.opening_day)


async def fill_in(context: Context, month: date, marks: Sequence[tuple[UUID, date, staff.Mark]]) -> None:
    """What someone decided about these days before they approve the pay."""
    if await staff.approved_at(context, month):
        raise refused(f"Pay for {staff.month_text(month)} is approved, so its days are locked.")
    still = {(worker.id, day) for worker, day in await unmarked(context, month)}
    if filled := await staff.fill_in(context, [each for each in marks if each[:2] in still]):
        after = {"month": staff.month_text(month), "days": filled}
        await audit.note(context, "attendance.filled", after=dict(after))
        context.changed("staff")


async def approve_pay(context: Context, month: date) -> None:
    place = await here(context)
    team = await members(context, place, month)
    earned = await pay.approve(context, workers(team), month, place.opening_day)
    if earned is None:
        return
    for slip in earned:
        await _send_slip(context, next(row for row in team if row.id == slip.person), slip, month)
    total = sum(slip.to_pay for slip in earned)
    await audit.note(context, "pay.approved", amount=total, after={"month": staff.month_text(month)})
    context.changed("staff")


async def send_payslip(context: Context, month: date, person: UUID) -> None:
    team, slips = await pay_of(context, month)
    slip = next((each for each in slips if each.person == person), None)
    if slip is None:
        raise not_found("This payslip")
    if not await staff.approved_at(context, month):
        raise refused(f"Approve the pay for {staff.month_text(month)} first. It can still change.")
    await _send_slip(context, next(row for row in team if row.id == person), slip, month)


async def _send_slip(context: Context, row: Member, slip: pay.Slip, month: date) -> None:
    text = f"your pay for {staff.month_text(month)} is {money(slip.to_pay)}: {money(slip.base)} for {slip.half_days / 2:g} days"
    if slip.overtime:
        text += f", {money(slip.overtime)} for overtime"
    if slip.tips:
        text += f", {money(slip.tips)} in tips from guests"
    if slip.advance:
        text += f", less an advance of {money(slip.advance)}"
    await _write_to(context, "payslip", row, f"{text}.")


async def mark_paid(
    context: Context, month: date, persons: Sequence[UUID], salary: pay.Salary | None, *, paid: bool
) -> None:
    if salary and salary.paid_on > (await here(context)).calendar_day:
        raise refused("This day is still to come.")
    if changed := await pay.mark_paid(context, month, persons, salary if paid else None, paid=paid):
        after = {"month": staff.month_text(month), "people": len(changed), "as": "paid" if paid else "not paid"}
        await audit.note(context, "pay.paid", after=after)
        context.changed("staff")


async def give_advance(context: Context, person: UUID, amount: int) -> None:
    place = await here(context)
    await _check_here(context, place, person)
    await pay.give_advance(context, person, amount, place.opening_day)
    await audit.note(context, "advance.given", subject=person, amount=amount)
    context.changed("staff")


async def set_overtime(context: Context, month: date, person: UUID, minutes: int) -> None:
    if month > (await here(context)).opening_day:
        raise refused("This month is still to come.")
    _, slips = await pay_of(context, month)
    if person not in {slip.person for slip in slips}:
        raise not_found("This person")
    if await pay.set_overtime(context, person, month, minutes):
        hours = f"{round(minutes / 60, 2):g}"
        after = {"month": staff.month_text(month), "hours": hours}
        await audit.note(context, "overtime.set", subject=person, after=dict(after))
        context.changed("staff")


async def pay_a_day(context: Context, persons: Sequence[UUID]) -> int | None:
    """What one of them costs on a day, on average. None if nobody typed their pay."""
    monthly = [each for each, _ in (await pay.rates(context, persons)).values() if each]
    return sum(monthly) // len(monthly) // 30 if monthly else None


async def cost(context: Context, outlet: UUID, first: date, last: date) -> int | None:
    """What the team costs on these days. None if that is not known."""
    own = replace(context, outlet=outlet)
    place = await here(own)
    last = min(last, place.opening_day)
    if first > last:
        return None
    return await pay.cost(own, workers(await members(own, place, first)), first, last)
