"""The first page of the Back office: how the restaurant is doing, and what needs the owner."""

from datetime import date, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query
from sqlalchemy import Row

from kosh import cash, orders, restaurants
from kosh.ai import briefings
from kosh.api import sales_shapes as shape
from kosh.api.access import may, office_right, owner
from kosh.api.routing import changes, reads
from kosh.api.shapes import Outlet
from kosh.billing import figures
from kosh.billing.figures import Period
from kosh.core.context import Context
from kosh.core.times import milliseconds
from kosh.counter import Here, activity, checking, here, overview, store
from kosh.customers import people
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


@router.get("/office/dashboard/details")
@reads(sees_sales)
async def get_dashboard_details(
    context: Context,
    first: Annotated[date, Query(alias="from")],
    last: Annotated[date, Query(alias="to")],
    first_before: Annotated[date, Query(alias="beforeFrom")],
    last_before: Annotated[date, Query(alias="beforeTo")],
) -> shape.DashboardDetails:
    """What takes longer to add up, so that the first numbers do not wait for it."""
    place = await here(context)
    mine, today = [place.outlet], place.opening_day
    now = Period(mine, first, last)
    runs = await overview.runs(context, place, now)
    runs_before = await overview.runs(context, place, Period(mine, first_before, last_before))
    known, again = await figures.known_guests(context, now)
    week = [Period(mine, today - timedelta(days=back + 6), today - timedelta(days=back)) for back in (1, 8)]
    compared = week if first == last else [now, Period(mine, first_before, last_before)]
    four_weeks = Period(mine, today - timedelta(days=28), today - timedelta(days=1))
    given: dict[str, tuple[int, int]] = {}
    for row in await figures.given_away(context, now):
        times, amount = given.get(row.what, (0, 0))
        given[row.what] = times + 1, amount + row.amount
    note = await briefings.newest(context, today - timedelta(days=7)) if context.is_owner else None
    owing = await people.owing(context) if await may(context, "customers.manage") else None
    captains = sorted(await figures.by_person(context, now, "captain"), key=lambda row: -row.sales)
    return shape.DashboardDetails(
        briefing=shape.Briefing(day=note.day, insights=note.insights) if note else None,
        expected_today=await overview.expected_today(context, place),
        runs=shape.HowItRuns(
            food_cost=shape.BeforeAndNow(now=runs.food_cost, before=runs_before.food_cost),
            rating=shape.BeforeAndNow(now=runs.rating, before=runs_before.rating),
            ratings=runs.ratings,
            kitchen_minutes=shape.BeforeAndNow(now=runs.kitchen_minutes, before=runs_before.kitchen_minutes),
            paying_minutes=shape.BeforeAndNow(now=runs.paying_minutes, before=runs_before.paying_minutes),
            known_guests=known,
            came_back=again,
        ),
        busy=[
            shape.BusyHour(weekday=row.weekday, hour=row.hour, sales=row.total // overview.WEEKS)
            for row in await figures.by_weekday_and_hour(context, four_weeks, place.zone)
        ],
        changes=[
            shape.DishChange(name=name, now=sold, before=sold_before)
            for name, sold, sold_before in await overview.changes(context, *compared)
        ],
        kinds=[shape.KindSales(kind=row.kind, bills=row.bills, sales=row.total) for row in await figures.by_kind(context, now)],
        given_away=[shape.GivenAway.model_validate({"what": what, "times": times, "amount": amount}) for what, (times, amount) in given.items()],
        captains=[shape.CaptainSales(name=row.name, bills=row.bills, sales=row.sales, minutes=row.minutes) for row in captains[:5]],
        owed=shape.Owed(customers=len(owing), amount=sum(row.amount for row in owing)) if owing else None,
    )  # fmt: skip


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
