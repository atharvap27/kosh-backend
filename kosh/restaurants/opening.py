"""When a restaurant is open. Hours after midnight belong to the day before."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Row

from kosh.core.context import Context

DAY = timedelta(days=1)
COOKING_TAKES = timedelta(minutes=25)
QUARTER = timedelta(minutes=15)
# The first and last weekday of a row. 0 is Monday.
WEEKDAYS = {
    "Every day": (0, 6),
    "Monday to Thursday": (0, 3),
    "Friday to Sunday": (4, 6),
    "Monday to Friday": (0, 4),
    "Saturday and Sunday": (5, 6),
}


@dataclass(frozen=True)
class Opening:
    opens: datetime
    closes: datetime
    last_pickup: datetime


async def rows(context: Context, outlet: UUID) -> Sequence[Row[Any]]:
    return await context.tx.all(
        "select days, opens, closes, last_pickup from restaurants.opening_hours where outlet_id = :outlet order by position",
        outlet=outlet,
    )


def _on(hours: Sequence[Row[Any]], day: date, zone: str) -> Opening:
    def is_on(row: Row[Any]) -> bool:
        first, last = WEEKDAYS[row.days]
        return first <= day.weekday() <= last

    row = next((each for each in hours if is_on(each)), hours[0])
    opens = datetime.combine(day, row.opens, ZoneInfo(zone))

    def after_opening(at: time) -> datetime:
        return datetime.combine(day if at > row.opens else day + DAY, at, ZoneInfo(zone))

    return Opening(opens, after_opening(row.closes), after_opening(row.last_pickup))


def current(
    hours: Sequence[Row[Any]], at: datetime, today: date, zone: str, until: Literal["closes", "last_pickup"]
) -> Opening:
    """The opening that is on now, or else the next one. `until` says what counts as its end."""
    first = _on(hours, today, zone)
    return first if at < getattr(first, until) else _on(hours, today + DAY, zone)


@dataclass(frozen=True)
class Pickup:
    """The first and last order of this day, or of the next one, and when an order placed now can be ready."""

    is_open: bool
    opens: datetime
    last: datetime
    times: list[datetime]


def pickup(hours: Sequence[Row[Any]], at: datetime, today: date, zone: str) -> Pickup:
    now = current(hours, at, today, zone, "last_pickup")
    times = _times(now, at)
    if times:
        return Pickup(at >= now.opens, now.opens, now.last_pickup, times)
    # Too late to cook anything before the last pickup.
    following = _on(hours, now.opens.astimezone(ZoneInfo(zone)).date() + DAY, zone)
    return Pickup(False, following.opens, following.last_pickup, _times(following, at))


def _times(opening: Opening, at: datetime) -> list[datetime]:
    """Every quarter of an hour, from the first moment an order can be ready."""
    quarter = QUARTER.total_seconds()
    earliest = (max(at, opening.opens) + COOKING_TAKES).timestamp()
    first = datetime.fromtimestamp(-(-earliest // quarter) * quarter, opening.opens.tzinfo)
    count = max(0, (opening.last_pickup - first) // QUARTER + 1)
    return [first + index * QUARTER for index in range(count)]
