"""Attendance, the roster and pay."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from kosh.api.shapes import Mark, Paise, Person, Shape

type Shift = Literal["day", "evening", "off"]


class PersonDays(Shape):
    person: Person
    # One for each day. Null if nobody marked it.
    marks: list[Mark | None]
    paid_days: float


class AttendanceMonth(Shape):
    # Empty for a month that is still to come.
    days: list[date]
    # The last day that can be marked.
    until: date
    people: list[PersonDays]


class DayMarks(Shape):
    day: date
    marks: Annotated[dict[UUID, Mark], Field(min_length=1, max_length=500)]


class PersonShifts(Shape):
    person: Person
    # From Monday to Sunday.
    shifts: list[Shift]


class RosterWeek(Shape):
    published: bool
    people: list[PersonShifts]


class ShiftChange(Shape):
    person: UUID
    day: date
    shift: Shift


class PayLine(Shape):
    # With the pay that this month was calculated with.
    person: Person
    base: int
    days_paid: float
    days_in_month: int
    overtime_hours: float
    overtime: int
    advance: int
    advance_on: date | None
    tips: int
    tip_bills: int
    to_pay: int
    paid: bool


class PayMonth(Shape):
    lines: list[PayLine]
    approved_at: int | None
    # For the payslips.
    restaurant: str
    place: str


class PaidPeople(Shape):
    people: Annotated[list[UUID], Field(min_length=1, max_length=500)]
    paid: bool


class NewAdvance(Shape):
    person: UUID
    amount: Annotated[Paise, Field(gt=0)]


class OvertimeChange(Shape):
    person: UUID
    # Of the whole month. It replaces what was there.
    minutes: Annotated[int, Field(ge=0, le=31 * 24 * 60)]


class PayExport(Shape):
    format: Literal["excel", "bank-file"]
