"""Closing the day: what was sold, what came in, what each till counted, and the Z report."""

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Row

from kosh import billing, cash, orders, payments
from kosh.billing import figures
from kosh.core import checks
from kosh.core.context import Context
from kosh.core.problems import not_allowed, refused
from kosh.core.times import milliseconds, now
from kosh.counter import Here, here
from kosh.counter.bills import long_place
from kosh.identity import approvals, devices, people
from kosh.messaging import write_down
from kosh.orders import Order
from kosh.payments import Money


@dataclass(frozen=True)
class ModeTotal:
    mode: str
    bills: int
    amount: int
    # What the payment company confirmed. The rest was marked by hand.
    provider_amount: int


@dataclass(frozen=True)
class PartPayments:
    """Money that came in on another day than its bill was finished, by mode."""

    on_open_bills: dict[str, int]
    on_earlier_days: dict[str, int]
    old_dues: dict[str, int]


@dataclass(frozen=True)
class Count:
    bills: int
    amount: int


@dataclass(frozen=True)
class Figures:
    sales: Row[Any]
    modes: dict[str, ModeTotal]
    part_payments: PartPayments
    # Printed bills that nobody paid. They are sales all the same.
    unpaid: Count
    voids: Count
    refunds: Count
    # In all tills, before anything went back.
    cash_received: int
    # For the captains, by how they came. They are no sales.
    tips: dict[str, int]


@dataclass(frozen=True)
class Drawer:
    """The cash of one till. What was given back on bills counts as paid out."""

    till: UUID
    count: Row[Any]
    received: int
    # For the captains. They get it with their pay.
    tips: int
    paid_out: int
    paid_out_for: str

    @property
    def expected(self) -> int:
        return int(self.count.opening) + self.received + self.tips - self.paid_out

    @property
    def counted(self) -> int:
        return cash.counted(self.count.notes)


@dataclass(frozen=True)
class Day:
    day: date
    row: Row[Any]
    figures: Figures
    drawer: Drawer


# ---------- which day
async def closed_report(context: Context, outlet: Here) -> Row[Any] | None:
    """The report of a day that was closed early, until the next one begins or somebody opens it."""
    last = await cash.last_closed(context, outlet.outlet)
    if last is None or cash.day_at(outlet.at, outlet.zone, outlet.day_ends) > last:
        return None
    following = await cash.day_row(context, outlet.outlet, last + timedelta(days=1))
    if following and following.opened_at:
        return None
    return await cash.report_of(context, outlet.outlet, day=last)


async def _to_close(context: Context, outlet: Here, *, lock: bool = False) -> Row[Any]:
    """A day that nobody closed waits until its cash is counted. Then comes the next."""
    day = min(await cash.oldest_open(context, outlet.outlet) or outlet.day, outlet.day)
    await cash.ensure_day(context, outlet.outlet, day)
    row = await cash.day_row(context, outlet.outlet, day, lock=lock)
    if row is None:
        raise RuntimeError("The day was just made")
    if row.closed_at:
        raise refused("This day is already closed.")
    return row


async def open_next(context: Context) -> None:
    outlet = await here(context)
    if await closed_report(context, outlet):
        await cash.ensure_day(context, outlet.outlet, outlet.day, opened=True)
    context.changed("day")


# ---------- who may
async def _my_count(context: Context, outlet: Here, row: Row[Any]) -> Row[Any]:
    """Only someone who may close the day, or whom a manager let do it at this till."""
    count = await cash.count_of(context, row.id, _till(context), outlet.details.opening_cash)
    if context.person is None or count.allowed_person_id != context.person:
        rights = await people.rights_of(context, context.person) if context.person else {}
        if "day.close" not in rights:
            if not context.sent:
                raise not_allowed()
            await checks.add(context, "not-allowed", count.id, action="count")
    return count


async def let_close(context: Context) -> None:
    outlet = await here(context)
    row = await _to_close(context, outlet)
    count = await cash.count_of(context, row.id, _till(context), outlet.details.opening_cash)
    approval = await approvals.need(context, "close-day", None)
    if context.person:
        await cash.allow(context, count.id, context.person, approval)
    context.changed("day")


def _till(context: Context) -> UUID:
    if context.till is None:
        raise refused("The day is closed at a till.")
    return context.till


# ---------- counting
async def today(context: Context) -> Day:
    outlet = await here(context)
    row = await _to_close(context, outlet)
    count = await _my_count(context, outlet, row)
    return Day(
        row.day,
        row,
        await _figures(context, outlet.outlet, row.day),
        await drawer_of(context, count, _till(context), row.day),
    )


async def _figures(context: Context, outlet: UUID, day: date) -> Figures:
    money = await payments.received_on(context, outlet, day)
    went_back = await payments.went_back_on(context, outlet, day)
    unpaid = await figures.unpaid_on(context, outlet, day)
    paid = await payments.of_orders(context, [row.order_id for row in unpaid])
    left = sum(row.total for row in unpaid) - sum(each.counted for rows in paid.values() for each in rows)
    return Figures(
        await figures.sales_of_day(context, outlet, day),
        {mode: _mode_total(mode, money, went_back.get(mode, 0)) for mode in payments.METHODS},
        PartPayments(
            _by_mode(money, "open"),
            dict.fromkeys(payments.METHODS, 0) | await payments.received_earlier(context, outlet, day),
            _by_mode(money, "dues"),
        ),
        Count(len(unpaid), left),
        Count(*await figures.voids_on(context, outlet, day)),
        Count(*await figures.refunds_on(context, outlet, day)),
        sum(each.amount for each in money if each.method == "cash"),
        await payments.tips_on(context, outlet, day),
    )


def _mode_total(mode: str, money: Sequence[Money], went_back: int) -> ModeTotal:
    """What came in, less what went back."""
    own = [each for each in money if each.method == mode]
    confirmed = sum(each.amount for each in own if each.provider != "by-hand")
    return ModeTotal(mode, sum(each.payments for each in own), sum(each.amount for each in own) - went_back, confirmed)


def _by_mode(money: Sequence[Money], place: str) -> dict[str, int]:
    return {
        mode: sum(each.amount for each in money if (each.method, each.place) == (mode, place))
        for mode in payments.METHODS
    }


async def drawer_of(context: Context, count: Row[Any], till: UUID, day: date) -> Drawer:
    """What should be in it, beside what was counted."""
    out, given_back = await cash.paid_out(context, till, day), await payments.cash_given_back(context, till, day)
    names = ", ".join(dict.fromkeys([row.what_for for row in out] + (["Refunds"] if given_back else [])))
    received, tips = await payments.cash_in_drawer(context, till, day)
    return Drawer(till, count, received, tips, sum(row.amount for row in out) + given_back, names)


async def save_pieces(context: Context, value: int, pieces: int) -> None:
    outlet = await here(context)
    row = await _to_close(context, outlet)
    await cash.save_pieces(context, (await _my_count(context, outlet, row)).id, value, pieces)
    context.changed("day")


async def save_reason(context: Context, reason: str, note: str) -> None:
    outlet = await here(context)
    row = await _to_close(context, outlet)
    await cash.save_reason(context, (await _my_count(context, outlet, row)).id, reason, note)
    context.changed("day")


async def pay_out(context: Context, amount: int, what_for: str, note: str) -> None:
    """Cash that left the drawer while the day runs. There cannot be more of it than is in the drawer."""
    outlet = await here(context)
    row = await _to_close(context, outlet, lock=True)
    await _my_count(context, outlet, row)
    await _take(context, outlet, row, _till(context), amount, what_for, note)


async def pay_from_office(context: Context, amount: int, what_for: str, note: str) -> None:
    """The Back office says that someone took cash from the till, such as for a supplier."""
    outlet, till = await here(context), await devices.busiest_till(context)
    if till is None:
        raise refused("There is no till that could have this cash.")
    await _take(context, outlet, await _to_close(context, outlet, lock=True), till, amount, what_for, note)


async def _take(
    context: Context, outlet: Here, row: Row[Any], till: UUID, amount: int, what_for: str, note: str
) -> None:
    count = await cash.count_of(context, row.id, till, outlet.details.opening_cash)
    if amount > (await drawer_of(context, count, till, row.day)).expected:
        raise refused("There is not that much cash in the drawer.")
    movement = await cash.pay_out(context, till, row.day, amount, what_for, note)
    await approvals.note(context, "cash.paid-out", movement, None, amount=amount, what_for=what_for)
    context.changed("day")


async def hint(context: Context, difference: int) -> tuple[UUID, str] | None:
    """A cash bill of exactly the amount that is missing."""
    if difference >= 0:
        return None
    outlet = await here(context)
    row = await _to_close(context, outlet)
    found = await payments.cash_payment_of(context, _till(context), row.day, -difference)
    if found is None:
        return None
    order = (await orders.find(context, [found]))[0]
    number, place = await billing.number_of(context, found), await long_place(context, order)
    where = f", {place[0].lower()}{place[1:]}," if place else ""
    return found, f"bill {number.short if number else ''}{where} was a cash bill of ₹{-difference / 100:,.0f}."


# ---------- closing
async def leave_open(context: Context) -> None:
    """A manager agrees that tables which are still eating move to tomorrow."""
    outlet = await here(context)
    row = await _to_close(context, outlet, lock=True)
    await _my_count(context, outlet, row)
    approval = await approvals.need(context, "open-orders", None)
    await cash.approve_open_orders(context, row.id, approval)
    await approvals.note(context, "day.open-orders", row.id, approval, amount=0)
    context.changed("day")


async def close(context: Context) -> Row[Any]:
    outlet = await here(context)
    row = await _to_close(context, outlet, lock=True)
    own = await _my_count(context, outlet, row)
    if not own.notes:
        raise refused("Count the cash in the drawer first.")
    if row.day == outlet.day:
        await _check_open_orders(context, outlet, row)
    drawers, missing = await _all_drawers(context, outlet, row)
    approval = await approvals.need(context, "without-till", None) if missing else None
    for drawer in drawers:
        if drawer.till == context.till and drawer.counted != drawer.expected and not drawer.count.reason:
            raise refused("The cash is not what Kosh expected. Say what happened first.")
        await cash.finish_count(context, drawer.count.id, drawer.expected, drawer.counted)

    closed_at, number = now(), await cash.next_report_number(context, outlet.outlet)
    content = await z_report(context, outlet.outlet, row.day, drawers, missing, number, closed_at)
    total = content["report"]["total"]
    await cash.mark_closed(context, row.id)
    saved = await cash.save_report(context, outlet.outlet, row.day, number, total, content, approval, closed_at)
    await approvals.note(context, "day.closed", saved, approval, amount=total, day=str(row.day), report=number)
    if outlet.details.z_report_to:
        words = _message(outlet, row.day, content["report"])
        await write_down(context, "z-report", saved, outlet.details.z_report_to, words)
    context.changed("day", "bills")
    done = await cash.report_of(context, outlet.outlet, day=row.day)
    if done is None:
        raise RuntimeError("The report was just saved")
    return done


async def z_report(
    context: Context,
    outlet: UUID,
    day: date,
    drawers: Sequence[Drawer],
    missing: Sequence[UUID],
    number: int,
    closed_at: datetime,
) -> dict[str, dict[str, Any]]:
    """The report as it is saved, and the details for the accountant."""
    of_day = await _figures(context, outlet, day)
    names = await devices.names(context, [*(drawer.till for drawer in drawers), *missing])
    person = (await people.names(context, [context.person])).get(context.person, "") if context.person else ""
    sales = of_day.sales
    report = {
        "number": number, "closed_at": milliseconds(closed_at), "closed_by": person, "bills": sales.bills, "before_tax": sales.before_tax,
        "cgst": sales.cgst, "sgst": sales.sgst, "round_off": sales.round_off, "total": sales.total,
        "modes": [asdict(mode) for mode in of_day.modes.values() if mode.mode not in ("online", "later") or mode.amount],
        "part_payments": asdict(of_day.part_payments), "discounts": sales.discounts, "voids": asdict(of_day.voids),
        "refunds": asdict(of_day.refunds),
        "tips": of_day.tips, "unpaid": asdict(of_day.unpaid), "cash_difference": sum(drawer.counted - drawer.expected for drawer in drawers),
    }  # fmt: skip
    details = {
        "tills": [
            {"name": names[drawer.till], "opening": drawer.count.opening, "received": drawer.received, "tips": drawer.tips, "paid_out": drawer.paid_out,
             "expected": drawer.expected, "counted": drawer.counted, "reason": drawer.count.reason, "note": drawer.count.note}
            for drawer in drawers
        ],
        "not_counted": [names[till] for till in missing],
        "by_hand": await _marked_by_hand(context, outlet, day),
    }  # fmt: skip
    return {"report": report, "details": details}


async def _check_open_orders(context: Context, outlet: Here, row: Row[Any]) -> None:
    open_orders: list[Order] = await orders.open_orders(context, outlet.outlet)
    printed = await billing.current_bills(context, [order.id for order in open_orders])
    if printed:
        numbers = ", ".join(sorted(bill.short for bill in printed.values()))
        raise refused(f"Printed, but not paid: {numbers}. Take the money, or mark it as not paid.")
    if open_orders and not row.open_orders_ok_at:
        approval = await approvals.need(context, "open-orders", None)
        await cash.approve_open_orders(context, row.id, approval)


async def _all_drawers(context: Context, outlet: Here, row: Row[Any]) -> tuple[list[Drawer], list[UUID]]:
    """Every till that was counted, and those that had cash but were not."""
    counted = await cash.tills_that_counted(context, row.id)
    used = await payments.drawers_on(context, outlet.outlet, row.day) | await cash.tills_that_paid_out(
        context, outlet.outlet, row.day
    )
    drawers = [
        await drawer_of(context, await cash.count_of(context, row.id, till, outlet.details.opening_cash), till, row.day)
        for till in sorted(counted)
    ]
    return drawers, sorted(used - counted)


async def _marked_by_hand(context: Context, outlet: UUID, day: date) -> list[dict[str, object]]:
    """For comparing with the bank."""
    rows = await payments.by_hand_on(context, outlet, day)
    numbers = await billing.numbers_of(context, [row.order_id for row in rows if row.order_id])
    return [
        {"at": milliseconds(row.at), "mode": row.method, "bill": numbers.get(row.order_id, "Old dues"),
         "proof": row.reference or f"card {row.card_last4}, code {row.approval_code}", "amount": row.amount}
        for row in rows
    ]  # fmt: skip


def _message(outlet: Here, day: date, report: dict[str, Any]) -> str:
    def rupees(paise: int) -> str:
        return f"₹{paise / 100:,.0f}"

    modes = ", ".join(f"{mode['mode']} {rupees(mode['amount'])}" for mode in report["modes"] if mode["amount"])
    return (
        f"{outlet.details.name}, {outlet.details.outlet}: Z report {report['number']} for {day:%d %b %Y}. {report['bills']} bills,"
        f" {rupees(report['total'])}. {modes}. Cash difference {rupees(report['cash_difference'])}. Closed by {report['closed_by']}."
    )


def shown_date(day: date, zone: str) -> datetime:
    """Noon, so that it is the same date everywhere in India's time."""
    return cash.start_of(day, zone, cash.NOON)
