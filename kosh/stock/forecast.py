"""When something runs out, from what was used on the same weekdays before. Plain sums, no database."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

LOOKS_BACK = 28
# Before this many days, a forecast would be a guess.
KNOWS_AFTER = 14
LOOKS_AHEAD = 60
# Fresh things are bought for a few days, the rest for a week.
FRESH = {"Vegetables", "Dairy", "Meat"}


@dataclass(frozen=True)
class Kitchen:
    """How the outlet cooks: which part of a day's food goes in each hour, and when its business day starts."""

    now: datetime
    today: date
    zone: str
    day_starts: time
    # The share of each hour of the clock. Together 1, or all 0 before the first sale.
    hours: Sequence[float]
    # What an approved idea takes off an order that comes tomorrow.
    less: Mapping[UUID, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Use:
    """What an item loses on each weekday, Monday first, in thousandths. `is_known` once there are enough days."""

    weekdays: Sequence[float] = (0.0,) * 7
    is_known: bool = False

    @property
    def each_day(self) -> float:
        return sum(self.weekdays) / 7


def runs_out(quantity: int, use: Use, kitchen: Kitchen) -> datetime | None:
    """The hour in which the last of it is used, or None if that is far away or nobody can know."""
    if not use.is_known or use.each_day <= 0 or not any(kitchen.hours):
        return None
    left = float(quantity)
    for ahead in range(LOOKS_AHEAD):
        day = kitchen.today + timedelta(days=ahead)
        starts = datetime.combine(day, kitchen.day_starts, ZoneInfo(kitchen.zone))
        for hour in range(24):
            at = starts + timedelta(hours=hour)
            if not kitchen.hours[at.hour] or at + timedelta(hours=1) <= kitchen.now:
                continue
            left -= use.weekdays[day.weekday()] * kitchen.hours[at.hour]
            if left <= 0:
                return at
    return None


def urgency(at: datetime | None, kitchen: Kitchen) -> str:
    """bad: today, tomorrow or at lunch the day after. warn: at dinner the day after."""
    if at is None:
        return "good"
    local = at.astimezone(ZoneInfo(kitchen.zone))
    days = (
        (local - timedelta(hours=kitchen.day_starts.hour, minutes=kitchen.day_starts.minute)).date() - kitchen.today
    ).days
    if days > 2:
        return "good"
    return "bad" if days < 2 or local.hour < 17 else "warn"


def usual_order(use: Use, kind: str, last_ordered: int | None) -> int:
    """As much as last time. Before the first order, what is used in a few days, in round numbers."""
    if last_ordered:
        return last_ordered
    needed = use.each_day * (3 if kind in FRESH else 7)
    step = 500 if needed < 5_000 else 1_000 if needed < 20_000 else 5_000
    return max(1_000, -int(-needed // step) * step)
