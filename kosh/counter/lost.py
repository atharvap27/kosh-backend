"""A bill number that a till used, while the bill itself never came. The owner says what happened to it."""

from datetime import date, datetime, time
from typing import Any
from uuid import UUID, uuid7
from zoneinfo import ZoneInfo

from sqlalchemy import Row

from kosh import billing, orders
from kosh.billing.sums import HUNDRED_PERCENT, TaxPart, Totals, divided
from kosh.core.context import Context, GivenNumber, Sent
from kosh.core.problems import refused
from kosh.core.times import from_milliseconds, now
from kosh.counter import here
from kosh.counter.bills import begin, header_of
from kosh.orders import Order

PAPER_ONLY = "Written up from the paper"
NEVER_PRINTED = "Never printed. The bill did not reach Kosh"


async def is_there(context: Context, check: Row[Any]) -> bool:
    series = await billing.series_of(context, _till_of(check), check.details["year"])
    number = check.details["number"]
    return series is not None and not await billing.missing_numbers(context, series.id, number, number)


async def never_printed(context: Context, check: Row[Any]) -> None:
    """The number is in the list as cancelled, for the GST file."""
    order = await _start(context, check, _last_seen(check))
    await billing.end_number(context, order.id, NEVER_PRINTED, was_used=True)
    orders.close(context, order, "cancelled", context.at, NEVER_PRINTED)
    await orders.save(context, order)


async def was_printed(context: Context, check: Row[Any], total: int, day: date, rate: int) -> None:
    """A bill with one line, so that sales and GST are right. How it was paid is not known."""
    if day > (await here(context)).calendar_day:
        raise refused("This day is still to come.")
    at = _last_seen(check)
    zone = ZoneInfo((await here(context)).zone)
    if at.astimezone(zone).date() != day:
        at = datetime.combine(day, time(20), zone)
    order = await _start(context, check, at)
    outlet, totals = await here(context), _backwards(total, rate)
    number = await billing.number_of(context, order.id)
    if number is None:
        raise RuntimeError("The number was just given")
    lines = [billing.BillLine(None, None, PAPER_ONLY, "", "", 1, totals.subtotal, rate, "")]
    header = await header_of(context, order, outlet)
    bill = await billing.issue(context, order.id, number.id, day, header, lines, totals, [])
    await billing.finish(context, bill, "paid", outlet.day, PAPER_ONLY)
    orders.close(context, order, "closed", context.at, PAPER_ONLY)
    await orders.save(context, order)


def _last_seen(check: Row[Any]) -> datetime:
    """Shortly before the next number of this till was used."""
    return min(from_milliseconds(check.details["before"]), now())


async def _start(context: Context, check: Row[Any], at: datetime) -> Order:
    outlet, number = await here(context), check.details["number"]
    order = Order(
        id=uuid7(), outlet_id=outlet.outlet, channel="counter", kind="takeaway", business_day=at.date(), rounding=outlet.rounding,
        service_gst=0, points_for_rupee=1, opened_at=at, opened_by=context.person, device_id=_till_of(check),
    )  # fmt: skip
    series = billing.Series(outlet.outlet, _till_of(check), outlet.details.prefix, check.details["year"])
    letter, _ = await billing.letter_and_last(context, series)
    text = f"{billing.prefix_in(series.prefix, series.year)}{letter}{number}"
    context.sent = Sent(at, None, {order.id: GivenNumber(series.year, number, text)})
    await context.tx.run("select set_config('kosh.at', :at, true)", at=at.isoformat())
    order.business_day = (await here(context)).day
    return await begin(context, outlet, order, till=_till_of(check))


def _backwards(total: int, rate: int) -> Totals:
    """What was sold, from a total that holds the GST already."""
    taxable = divided(total * HUNDRED_PERCENT, HUNDRED_PERCENT + rate)
    half = divided(taxable * rate, 2 * HUNDRED_PERCENT)
    taxes = (TaxPart(rate, taxable, half),) if rate else ()
    return Totals(taxable, 0, 0, 0, 0, taxable, taxes, half, total - taxable - 2 * half, total)


def _till_of(check: Row[Any]) -> UUID:
    return UUID(check.details["device"])
