"""Closing the day at the till."""

from dataclasses import asdict

from fastapi import APIRouter

from kosh.api import bill_shapes as shape
from kosh.api.access import till
from kosh.api.routing import changes, reads
from kosh.core.context import Context
from kosh.core.problems import Problem
from kosh.core.times import milliseconds
from kosh.counter import day, here

router = APIRouter()


@router.get("/day")
@reads(till)
async def get_day(context: Context) -> shape.DayState:
    outlet = await here(context)
    closed = await day.closed_report(context, outlet)
    if closed:
        return shape.DayState(closed=shape.ZReport.model_validate(closed.report["report"]))
    try:
        today = await day.today(context)
    except Problem as problem:
        if problem.code == "not-allowed":
            return shape.DayState()
        raise
    figures, drawer = today.figures, today.drawer
    return shape.DayState(
        open=shape.OpenDay(
            date=milliseconds(day.shown_date(today.day, outlet.zone)), bills=figures.sales.bills, sales=figures.sales.total,
            modes=[shape.ModeTotal.model_validate(asdict(figures.modes[mode])) for mode in ("upi", "card", "online")],
            later=figures.modes["later"].amount, part_payments=shape.PartPayments.model_validate(asdict(figures.part_payments)),
            unpaid=shape.BillCount.model_validate(asdict(figures.unpaid)), tips=figures.tips,
            cash=shape.DrawerShape(
                opening=drawer.count.opening, received=drawer.received, tips=drawer.tips, elsewhere=figures.cash_received - drawer.received,
                given_back=figures.cash_received - figures.modes["cash"].amount,
                paid_out=shape.PaidOut(label=f"Paid out, {drawer.paid_out_for}" if drawer.paid_out else "Paid out", amount=drawer.paid_out),
                expected=drawer.expected, counts=drawer.count.notes, counted=drawer.counted, reason=drawer.count.reason, note=drawer.count.note,
            ),
            open_orders_approved=today.row.open_orders_ok_at is not None,
        )
    )  # fmt: skip


@router.post("/day/allow", status_code=204)
@changes(till)
async def let_close_day(context: Context) -> None:
    """After a manager agreed that this person closes the day."""
    await day.let_close(context)


@router.put("/day/cash-count", status_code=204)
@changes(till, waits=True)
async def save_cash_count(context: Context, body: shape.CashPieces) -> None:
    await day.save_pieces(context, body.value, body.pieces)


@router.put("/day/cash-reason", status_code=204)
@changes(till, waits=True)
async def save_cash_reason(context: Context, body: shape.CashReason) -> None:
    await day.save_reason(context, body.reason, body.note)


@router.post("/day/cash-out", status_code=204)
@changes(till, waits=True)
async def pay_cash_out(context: Context, body: shape.CashOut) -> None:
    await day.pay_out(context, body.amount, body.what_for, body.note)


@router.get("/day/cash-hint")
@reads(till)
async def get_cash_hint(context: Context, difference: int) -> shape.CashHint | None:
    found = await day.hint(context, difference)
    return shape.CashHint(bill_id=found[0], text=found[1]) if found else None


@router.post("/day/approve-open-orders", status_code=204)
@changes(till)
async def approve_open_orders(context: Context) -> None:
    await day.leave_open(context)


@router.post("/day/close")
@changes(till)
async def close_day(context: Context) -> shape.ZReport:
    return shape.ZReport.model_validate((await day.close(context)).report["report"])


@router.post("/day/open", status_code=204)
@changes(till)
async def open_new_day(context: Context) -> None:
    await day.open_next(context)
