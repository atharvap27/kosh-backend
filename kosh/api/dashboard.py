"""The first page of the Back office: how the restaurant is doing, and what needs the owner."""

from datetime import date, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query
from sqlalchemy import Row

from kosh import cash, orders, restaurants
from kosh.api import sales_shapes as shape
from kosh.api.access import may, office_right, owner
from kosh.api.routing import changes, reads
from kosh.api.shapes import Outlet
from kosh.billing import figures
from kosh.billing.figures import Period
from kosh.core.context import Context
from kosh.core.times import milliseconds
from kosh.counter import Here, activity, checking, here, store
from kosh.stock import suppliers

router = APIRouter()
sees_sales = office_right("sales.see")


def totals(row: Row[Any]) -> shape.Totals:
    return shape.Totals(sales=row.total, bills=row.bills, guests=row.guests, discounts=row.discounts)


def modes(found: list[figures.Mode]) -> list[shape.ModeAmount]:
    return [shape.ModeAmount.model_validate(vars(each)) for each in found]


@router.get("/office/dashboard")
@reads(sees_sales)
async def get_dashboard(
    context: Context,
    first: Annotated[date, Query(alias="from")],
    last: Annotated[date, Query(alias="to")],
    first_before: Annotated[date, Query(alias="beforeFrom")],
    last_before: Annotated[date, Query(alias="beforeTo")],
) -> shape.DashboardFacts | None:
    """Null for an outlet that never had a bill."""
    outlet = await here(context)
    mine = [outlet.outlet]
    if not await figures.has_any(context, mine):
        return None
    now = Period(mine, first, last)
    before = Period(mine, first_before, last_before, outlet.same_time(last, last_before))
    whole_day = Period(mine, first_before, last_before)
    hours: dict[int, int] = {}
    hours_before: dict[int, int] = {}
    if first == last:
        hours = await figures.by_hour(context, now, outlet.zone)
        hours_before = await figures.by_hour(context, whole_day, outlet.zone)
    yesterday = outlet.opening_day - timedelta(days=1)
    report = (await cash.reports_between(context, outlet.outlet, yesterday, yesterday)).get(yesterday)
    missing = report.report["report"]["cash_difference"] if report else 0
    tables = {order.table_id for order in await orders.open_orders(context, outlet.outlet)} - {None}
    sees_stock = await may(context, "stock.manage")
    out = await store.running_out(context) if sees_stock else []
    owed = await suppliers.everyone(context) if sees_stock else []
    return shape.DashboardFacts(
        now=totals((await figures.sales(context, now))[outlet.outlet]),
        before=totals((await figures.sales(context, before))[outlet.outlet]),
        hours=[
            shape.HourSales(hour=hour, now=hours.get(hour, 0), before=hours_before.get(hour, 0))
            for hour in sorted({*hours, *hours_before})
        ],
        days=[shape.DaySales(day=row.day, sales=row.total) for row in await figures.by_day(context, now)],
        days_before=[shape.DaySales(day=row.day, sales=row.total) for row in await figures.by_day(context, before)],
        dishes=[dish_sales(row) for row in await figures.dishes(context, now, most=5)],
        modes=modes(await figures.by_mode(context, now)),
        busy_tables=len(tables),
        short_till=shape.ShortTill(amount=-missing, by=report.by, reason=cash.why_different(report), day=yesterday)
        if report and missing < 0
        else None,
        checks=[
            shape.Check.model_validate({**row._mapping, "at": milliseconds(row.at)})
            for row in await checking.waiting(context)
        ]
        if context.is_owner
        else [],
        cancelling=await _cancelling(context, outlet),
        running_out=[
            shape.RunningOut(name=item.name, at=milliseconds(item.runs_out_at)) for item in out if item.runs_out_at
        ],
        dues=[shape.SupplierDue(amount=row.due, pay_by=row.pay_by) for row in owed if row.pay_by],
    )


async def _cancelling(context: Context, outlet: Here) -> shape.Cancelling | None:
    four_weeks_ago = outlet.opening_day - timedelta(days=28)
    if not context.is_owner or not await figures.has_any(context, [outlet.outlet], four_weeks_ago):
        return None
    row = await activity.cancels_often(context)
    return shape.Cancelling.model_validate(row._asdict()) if row else None


def dish_sales(row: Row[Any]) -> shape.DishSales:
    return shape.DishSales(name=row.name, category=row.category, food=row.food, quantity=row.quantity, sales=row.amount)


@router.get("/office/outlets/overview")
@reads(owner)
async def get_outlets_overview(
    context: Context,
    first: Annotated[date, Query(alias="from")],
    last: Annotated[date, Query(alias="to")],
    first_before: Annotated[date, Query(alias="beforeFrom")],
    last_before: Annotated[date, Query(alias="beforeTo")],
) -> list[shape.OutletFacts]:
    result = []
    for outlet, name in await restaurants.outlets(context):
        context.outlet = outlet
        place = await here(context)
        day = await cash.day_row(context, outlet, place.opening_day)
        week = Period([outlet], place.opening_day - timedelta(days=6), place.opening_day)
        before = Period([outlet], first_before, last_before, place.same_time(last, last_before))
        result.append(
            shape.OutletFacts(
                outlet=Outlet(id=outlet, name=name),
                now=totals(await _sales(context, Period([outlet], first, last))),
                before=totals(await _sales(context, before)),
                week_sales=(await _sales(context, week)).total,
                open=day is not None and day.closed_at is None,
                food_cost=store.share(await store.food_cost(context, [outlet], first, last), outlet),
            )
        )
    return result


async def _sales(context: Context, period: Period) -> Row[Any]:
    return (await figures.sales(context, period))[period.outlets[0]]


@router.post("/office/checks/{check}/answer", status_code=204)
@changes(owner)
async def answer_check(context: Context, check: UUID, body: shape.CheckAnswer) -> None:
    told = body.paper
    paper = checking.PaperBill(told.total, told.day, told.gst * 100) if told else None
    await checking.answer(context, check, body.answer, paper)
