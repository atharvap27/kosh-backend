"""Which days a question means. Gemini only picks a name such as `last-week`; the dates come from here."""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

type When = Literal[
    "today", "yesterday", "day-before-yesterday", "same-day-last-week", "this-week", "last-week", "last-7-days", "last-weekend",
    "last-30-days", "last-8-weeks", "this-month", "last-month", "this-financial-year", "last-weekday", "dates",
]  # fmt: skip
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
LONGEST = 400


@dataclass(frozen=True)
class Days:
    first: date
    last: date
    # What they are compared with.
    first_before: date
    last_before: date

    @property
    def many(self) -> int:
        return (self.last - self.first).days + 1

    @property
    def text(self) -> str:
        return days_text(self.first, self.last)

    @property
    def text_before(self) -> str:
        return days_text(self.first_before, self.last_before)

    @property
    def every(self) -> list[date]:
        return [self.first + timedelta(days=ahead) for ahead in range(self.many)]


def day_text(day: date) -> str:
    return f"{day:%A} {day.day} {day:%B}"


def days_text(first: date, last: date) -> str:
    """ "21 to 27 December" """
    if first == last:
        return day_text(first)
    year = f" {first.year}" if first.year != last.year else ""
    month = f" {first:%B}" if year or first.month != last.month else ""
    return f"{first.day}{month}{year} to {last.day} {last:%B}{f' {last.year}' if year else ''}"


def month_before(day: date) -> date:
    """The first of the month before."""
    return (day.replace(day=1) - timedelta(days=1)).replace(day=1)


def _parsed(text: str, today: date) -> date:
    try:
        return min(date.fromisoformat(text), today)
    except ValueError:
        return today


def days_for(when: When, today: date, *, weekday: str = "", first: str = "", last: str = "") -> Days:
    def back(days: int, many: int = 1, step: int | None = None) -> Days:
        """`many` days that end `days` ago, and the same number of days a week or so before."""
        end = today - timedelta(days=days)
        shift = timedelta(days=step or (7 if many == 1 else many))
        start = end - timedelta(days=many - 1)
        return Days(start, end, start - shift, end - shift)

    this_month = today.replace(day=1)
    match when:
        case "today":
            return back(0)
        case "yesterday":
            return back(1)
        case "day-before-yesterday":
            return back(2)
        case "same-day-last-week":
            return back(7)
        case "this-week":
            return back(0, today.weekday() + 1, 7)
        case "last-week":
            return back(today.weekday() + 1, 7)
        case "last-7-days":
            return back(0, 7)
        case "last-30-days":
            return back(0, 30)
        case "last-8-weeks":
            return back(0, 56)
        case "last-weekend":
            return back((today.weekday() + 1) % 7 or 7, 2, 7)
        case "last-weekday":
            wanted = WEEKDAYS.index(weekday) if weekday in WEEKDAYS else today.weekday()
            return back((today.weekday() - wanted) % 7 or 7)
        case "this-month":
            start = month_before(today)
            return Days(this_month, today, start, min(start + (today - this_month), this_month - timedelta(days=1)))
        case "last-month":
            start, end = month_before(today), this_month - timedelta(days=1)
            return Days(start, end, month_before(start), start - timedelta(days=1))
        case "this-financial-year":
            start = date(today.year - (today.month < 4), 4, 1)
            return Days(start, today, start.replace(year=start.year - 1), today - timedelta(days=365))
        case "dates":
            end = _parsed(last or first, today)
            start = max(min(_parsed(first, today), end), end - timedelta(days=LONGEST))
            return back((today - end).days, (end - start).days + 1)
