"""What the counter, the captains and the kitchen do. Each step here uses several modules at once.

It has no tables of its own. The API and the background jobs both call it, so a rule exists only once.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Row

from kosh import cash, restaurants
from kosh.billing import Series, financial_year
from kosh.core.context import Context

SERVICE_CHARGE = 5
SERVICE_GST = 500


@dataclass(frozen=True)
class Here:
    """The outlet, and which day it is there."""

    outlet: UUID
    details: Row[Any]
    zone: str
    day_ends: time
    at: datetime
    # Of sales and money. It may be yesterday's, and jumps ahead once today was closed.
    day: date

    @property
    def charges_gst(self) -> bool:
        return restaurants.charges_gst(self.details)

    @property
    def rounding(self) -> Literal["nearest", "down"]:
        return "down" if self.details.rounding.startswith("Down") else "nearest"

    @property
    def calendar_day(self) -> date:
        """The date that a bill made now shows."""
        return self.at.astimezone(ZoneInfo(self.zone)).date()

    @property
    def opening_day(self) -> date:
        """Whose opening hours count now. At 1 am it is still the evening before, also after the day was closed."""
        return cash.day_at(self.at, self.zone, self.day_ends)

    @property
    def ends_at(self) -> datetime:
        return cash.start_of(self.opening_day, self.zone, self.day_ends) + timedelta(days=1)

    def same_time(self, last: date, last_before: date) -> datetime | None:
        """A day that is not over is compared with the other day up to the same time."""
        if last < self.opening_day:
            return None
        so_far = self.at - cash.start_of(self.opening_day, self.zone, self.day_ends)
        return cash.start_of(last_before, self.zone, self.day_ends) + so_far

    def series(self, till: UUID | None) -> Series:
        return Series(self.outlet, till, self.details.prefix, financial_year(self.calendar_day))


async def here(context: Context) -> Here:
    outlet, at = context.outlet_id, context.at
    details = await restaurants.for_bills(context, outlet)
    ends = cash.day_ends(details.day_ends_at, await restaurants.hours(context, outlet))
    day = cash.day_at(at, details.time_zone, ends)
    if context.sent:
        # A till knows for which day it sold something, also if another till closed that day meanwhile.
        told = context.sent.day
        day = told if told and abs((told - day).days) <= 1 else day
    else:
        closed = await cash.last_closed(context, outlet)
        if closed and closed >= day:
            day = closed + timedelta(days=1)
    return Here(outlet, details, details.time_zone, ends, at, day)
