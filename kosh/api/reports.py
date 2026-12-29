"""The reports of the Back office. Each gives the numbers of its days; the app writes the sentences."""

from collections.abc import Sequence
from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from kosh import billing, cash, restaurants
from kosh.api import sales_shapes as shape
from kosh.api.access import may, office_right
from kosh.api.dashboard import dish_sales, modes, totals
from kosh.api.routing import changes, reads
from kosh.billing import figures, gst, gstr1
from kosh.billing.figures import Period
from kosh.billing.gst import Dates
from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.core.times import milliseconds
from kosh.counter import store, team
from kosh.stock import figures as stock_figures

router = APIRouter(prefix="/office/reports")
sees_sales = office_right("sales.see")
type First = Annotated[date, Query(alias="from")]
type Last = Annotated[date, Query(alias="to")]


async def _outlets(context: Context) -> dict[UUID, str]:
    """The owner sees every outlet, a manager only their own."""
    every = await restaurants.outlets(context)
    return {outlet: name for outlet, name in every if context.is_owner or outlet == context.outlet}


def _here(context: Context, first: date, last: date) -> Period:
    return Period([context.outlet_id], first, last)


def _percent(rates: Sequence[int]) -> list[float]:
    return [rate / 100 for rate in rates]


# ---------- GST
@router.get("/gst")
@reads(sees_sales)
async def get_gst(context: Context, first: First, last: Last) -> shape.GstFacts:
    outlets = await _outlets(context)
    dates = Dates(list(outlets), first, last)
    rows = await gst.by_outlet(context, dates)
    codes: dict[str, int] = {}
    for row in await gst.by_code(context, dates):
        codes[row.code] = codes.get(row.code, 0) + row.taxable
    return shape.GstFacts(
        outlets=[
            shape.GstOutlet(
                name=outlets[row.outlet], bills=row.bills, taxable=row.taxable, cgst=row.cgst, sgst=row.sgst, total=row.total,
                rates=_percent(row.rates),
            )
            for row in sorted(rows, key=lambda row: list(outlets).index(row.outlet))
        ],
        companies=shape.PartOfSales(
            bills=sum(row.company_bills for row in rows), taxable=sum(row.company_taxable for row in rows)
        ),
        codes=[shape.CodeSales(code=code, taxable=taxable) for code, taxable in sorted(codes.items(), reverse=True)],
        credit_notes=shape.PartOfSales(bills=sum(row.notes for row in rows), taxable=sum(row.given_back for row in rows)),
        voids=sum(row.voids for row in rows),
        wrong_gstins=len(await gst.wrong_gstins(context, dates)),
        missing_numbers=await gst.missing_numbers(context, list(outlets)),
    )  # fmt: skip


@router.get("/gst/wrong-gstins")
@reads(sees_sales)
async def get_wrong_gstins(context: Context, first: First, last: Last) -> list[shape.CompanyBill]:
    rows = await gst.wrong_gstins(context, Dates(list(await _outlets(context)), first, last))
    return [shape.CompanyBill(id=row.order_id, number=row.short, day=row.day, total=row.total, gstin=row.gstin) for row in rows]  # fmt: skip


@router.put("/gst/bills/{sale}/gstin", status_code=204)
@changes(sees_sales)
async def fix_gstin(context: Context, sale: UUID, body: shape.RightGstin) -> None:
    if not gst.is_gstin(body.gstin):
        raise refused("This GSTIN cannot be right. Compare each letter with the customer's.")
    bill = await billing.current_bill(context, sale)
    if bill is None or bill.outlet_id not in await _outlets(context) or not bill.buyer_gstin:
        raise not_found("This bill")
    await gst.correct_gstin(context, bill.id, body.gstin)
    await audit.note(context, "gstin.corrected", subject=sale, before={"gstin": bill.buyer_gstin}, after={"gstin": body.gstin})  # fmt: skip
    context.changed("bills")


@router.get("/gst/file")
@reads(sees_sales)
async def get_gst_file(context: Context, first: First, last: Last) -> list[shape.GstFile]:
    """One file for each GSTIN."""
    if (first.year, first.month) != (last.year, last.month):
        raise refused("The GST portal wants one month in each file. Choose days of one month.")
    files = await gstr1.files(context, Dates(list(await _outlets(context)), first, last))
    if not files:
        raise refused("There is no bill with your GSTIN on these days, so there is nothing to file.")
    return [shape.GstFile(gstin=None if len(files) == 1 else file["gstin"], content=file) for file in files]


# ---------- the Z reports
@router.get("/z")
@reads(sees_sales)
async def get_z_reports(context: Context, first: First, last: Last) -> list[shape.ZLine]:
    """Newest first. A closed day shows what its report said, also if a bill came later."""
    closed = await cash.reports_between(context, context.outlet_id, first, last)
    lines = {
        day: shape.ZLine(
            day=day, number=row.number, by=row.by, bills=row.report["report"]["bills"], sales=row.report["report"]["total"],
            difference=row.report["report"]["cash_difference"], reason=cash.why_different(row),
        )
        for day, row in closed.items()
    }  # fmt: skip
    for row in await figures.by_day(context, _here(context, first, last)):
        if row.day not in lines:
            lines[row.day] = shape.ZLine(
                day=row.day, number=None, by="", bills=row.bills, sales=row.total, difference=0, reason=""
            )
    return [lines[day] for day in sorted(lines, reverse=True)]


@router.get("/z/{day}")
@reads(sees_sales)
async def get_day_report(context: Context, day: date) -> shape.DayReport | None:
    """Null while the day is open."""
    outlet = context.outlet_id
    row = (await cash.reports_between(context, outlet, day, day)).get(day)
    if row is None:
        return None
    report = row.report["report"]
    none = {"bills": 0, "amount": 0}
    same = {key: report[key] for key in ("number", "bills", "before_tax", "cgst", "sgst", "round_off", "total", "discounts", "part_payments", "voids", "cash_difference")}  # fmt: skip
    return shape.DayReport.model_validate(
        {
            **same, "day": day, "closed_by": row.by, "refunds": report.get("refunds", none), "tips": report.get("tips", {}),
            "rates": _percent(await figures.rates(context, _here(context, day, day))),
            "modes": [{"mode": each["mode"], "amount": each["amount"]} for each in report["modes"]],
            "late": [
                {"number": bill.short, "till": bill.till, "at": milliseconds(bill.at), "amount": bill.total}
                for bill in await figures.came_later(context, outlet, day, row.closed_at)
            ],
        }
    )  # fmt: skip


# ---------- what sold, how it was paid, and by whom
@router.get("/items")
@reads(sees_sales)
async def get_items(context: Context, first: First, last: Last) -> list[shape.SoldDish]:
    shares = {recipe.name: recipe.cost / recipe.price for recipe in await store.recipe_book(context) if recipe.price}
    return [
        shape.SoldDish(**dict(dish_sales(row)), food_cost=shares.get(row.name))
        for row in await figures.dishes(context, _here(context, first, last))
    ]


@router.get("/categories")
@reads(sees_sales)
async def get_categories(context: Context, first: First, last: Last) -> list[shape.CategorySales]:
    found = await figures.by_category(context, _here(context, first, last))
    return [shape.CategorySales(name=name, sales=amount) for name, amount in found]


@router.get("/payments")
@reads(sees_sales)
async def get_payments(context: Context, first: First, last: Last) -> list[shape.ModeAmount]:
    return modes(await figures.by_mode(context, _here(context, first, last)))


@router.get("/leaks")
@reads(sees_sales)
async def get_leaks(context: Context, first: First, last: Last) -> list[shape.Leak]:
    return [
        shape.Leak(
            what=row.what, percent=row.percent, at=milliseconds(row.at), day=row.day, sale=row.sale, number=row.number, reason=row.reason,
            by=row.by or "", approved_by=row.approved_by or "", amount=row.amount,
        )
        for row in await figures.given_away(context, _here(context, first, last))
    ]  # fmt: skip


@router.get("/staff")
@reads(sees_sales)
async def get_staff_sales(context: Context, first: First, last: Last) -> list[shape.PersonSales]:
    """Captains by the tables they served, everyone else by the money they took."""
    period = _here(context, first, last)
    captains = await figures.by_person(context, period, "captain")
    known = {row.id for row in captains}
    billers = [row for row in await figures.by_person(context, period, "biller") if row.id not in known]
    return [
        shape.PersonSales(
            id=row.id, name=row.name, role="Captain" if row.id in known else row.title, bills=row.bills, sales=row.sales,
            discounts=0 if row.id in known else row.discounts, minutes=row.minutes,
        )
        for row in [*captains, *billers]
    ]  # fmt: skip


@router.get("/outlets")
@reads(sees_sales)
async def get_outlet_sales(context: Context, first: First, last: Last) -> list[shape.OutletSales]:
    result = []
    sees_pay = await may(context, "pay.see")
    for outlet, name in (await _outlets(context)).items():
        period = Period([outlet], first, last)
        best = await figures.dishes(context, period, most=1)
        sold = (await figures.sales(context, period))[outlet]
        pay = await team.cost(context, outlet, first, last) if sees_pay else None
        result.append(
            shape.OutletSales(
                name=name,
                totals=totals(sold),
                best_dish=best[0].name if best else "",
                food_cost=store.share(await store.food_cost(context, [outlet], first, last), outlet),
                staff_cost=pay / sold.before_tax if pay is not None and sold.before_tax > 0 else None,
            )
        )
    return result


# ---------- the store
@router.get("/stock")
@reads(sees_sales)
async def get_stock_use(context: Context, first: First, last: Last) -> list[shape.StockUse]:
    """What cost the most without being on a bill comes first."""
    return [
        shape.StockUse(id=row.id, name=row.name, unit=row.unit, planned=row.planned, actual=row.planned + row.extra, worth=row.worth)
        for row in await stock_figures.use(context, first, last)
    ]  # fmt: skip


@router.get("/food-cost")
@reads(sees_sales)
async def get_food_cost(context: Context, first: First, last: Last) -> list[shape.FoodCostDay]:
    outlet = context.outlet_id
    costs = await store.food_cost(context, [outlet], first, last)
    sales = {row.day: row.taxable for row in await figures.by_day(context, _here(context, first, last))}
    days = sorted({*sales, *(day for _, day in costs)})
    return [
        shape.FoodCostDay(day=day, sales=sales.get(day, 0), cost=costs.get((outlet, day), (0, 0))[0], covered=costs.get((outlet, day), (0, 0))[1])
        for day in days
    ]  # fmt: skip
