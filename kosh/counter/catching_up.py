"""A till that comes back: in which order its changes are taken, what is kept for a person to look at, and which bills never came."""

from datetime import datetime, timedelta
from uuid import UUID, uuid5

from kosh import billing, orders
from kosh.core import checks
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.times import milliseconds, now
from kosh.counter import here
from kosh.identity import devices

WRONG_CLOCK = timedelta(minutes=10)
# Of one series. Older gaps were asked about long ago.
LOOKS_BACK = 2000


async def note_clock(context: Context, told: datetime) -> None:
    """Asks once a day about a till whose clock is wrong."""
    wrong_by = told - now()
    if abs(wrong_by) > WRONG_CLOCK and context.device:
        subject = uuid5(context.device, f"clock {(await here(context)).opening_day}")
        await checks.add(
            context, "wrong-clock", subject, device=str(context.device), minutes=round(wrong_by.total_seconds() / 60)
        )


async def look_for_missing_bills(context: Context, year: str, last: int) -> None:
    """Nothing waits at this till any more, so each number that it used must be here."""
    series = await billing.series_of(context, context.till, year) if context.till else None
    if series is None:
        return
    for number in await billing.missing_numbers(context, series.id, max(1, last - LOOKS_BACK), last):
        before, after = await billing.neighbours(context, series.id, number)
        await checks.add(
            context, "missing-bill", missing_id(series.id, number), device=str(context.device), year=year, number=number,
            bill=f"{series.letter}{number}", after=milliseconds(before), before=milliseconds(after or now()),
        )  # fmt: skip


def missing_id(series: UUID, number: int) -> UUID:
    return uuid5(series, str(number))


async def report(context: Context, waiting: int, waiting_bills: int, year: str, last_bill: int) -> None:
    await devices.report(context, waiting, waiting_bills)
    if waiting == 0:
        await look_for_missing_bills(context, year, last_bill)


async def look_at_silent(database: Database) -> None:
    """For the clock. A till that went away with bills on it may be broken, and only the owner can find out."""
    async with database.transaction() as tx:
        silent = await tx.all("select * from identity.silent_devices()")
    for row in silent:
        async with database.transaction(row.restaurant_id) as tx:
            context = Context(tx, restaurant=row.restaurant_id, outlet=row.outlet_id)
            await checks.add(context, "device-removed", row.id, what="silent", device=str(row.id))


async def mark_order(context: Context, order: UUID, what: str, amount: int = 0) -> None:
    """Something that a till did with this bill did not fit any more. A person should look at it."""
    if await orders.find(context, [order]):
        await checks.add(context, "changed-twice", order, amount, what="aside", doing=what)
