"""Sales in the Back office: the list of bills, one bill, refunds, voids and exports."""

import asyncio
from datetime import date
from typing import Annotated, Literal
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import Response

from kosh import billing, payments
from kosh.api import sales_shapes as shape
from kosh.api import views
from kosh.api.access import office, office_right
from kosh.api.bill_shapes import BillKind, LineShare, PaymentMode, Print
from kosh.api.convert import pdf, pin_result
from kosh.api.routing import changes, entered, reads
from kosh.api.shapes import Locked, Ok, WrongTry
from kosh.billing import credit_notes, figures, listing
from kosh.billing.figures import SOLD, Period
from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import refused
from kosh.core.times import milliseconds
from kosh.counter import checking, prints, refunds, sending
from kosh.identity import people, pins
from kosh.payments import refunds as money_back
from kosh.printing.tables import Table, tables

router = APIRouter()
sees_sales, may_void = office_right("sales.see"), office_right("bill.void")
MOST_DAYS = 31


@router.get("/office/sales")
@reads(sees_sales)
async def get_sales(
    context: Context,
    first: Annotated[date, Query(alias="from")],
    last: Annotated[date, Query(alias="to")],
    kind: BillKind | None = None,
    mode: PaymentMode | None = None,
    staff: str | None = None,
    status: Literal["paid", "refund", "void"] | None = None,
    # Not in the address, because it may be a mobile number, and addresses end up in logs.
    find: Annotated[str, Header(alias="X-Kosh-Find", max_length=300)] = "",
) -> shape.SalesList:
    wanted = listing.Filter(first, last, unquote(find), kind, mode, staff, status)
    rows, about = await listing.find(context, context.outlet_id, wanted)
    return shape.SalesList(
        sales=[
            shape.SaleRow(
                id=row.id, number=row.number, place=row.place, day=row.day, at=milliseconds(row.at), customer=row.customer,
                modes=row.modes, status=row.status, total=row.total,
            )
            for row in rows
        ],
        more=about.found - len(rows), bills=about.bills, amount=about.amount, staff=about.staff,
    )  # fmt: skip


@router.get("/office/sales/{sale}")
@reads(sees_sales)
async def get_sale(context: Context, sale: UUID) -> shape.Sale | None:
    paper = await billing.current_bill(context, sale)
    if paper is None or paper.outlet_id != context.outlet or paper.state not in SOLD:
        return None
    bill = await views.bill(context, sale)
    notes = (await credit_notes.of_bills(context, [paper.id]))[paper.id]
    money = await money_back.of_credit_notes(context, [note.id for note in notes])
    refunded = sum(note.total for note in notes)
    paid = (await payments.of_orders(context, [sale]))[sale]
    status: shape.SaleStatus = (
        "void" if any(note.kind == "void" for note in notes)
        else "refunded" if notes and refunded >= paper.total
        else "part-refund" if notes else "paid"
    )  # fmt: skip
    return shape.Sale(
        bill=bill, day=paper.business_day, total=paper.total, status=status, refunded=refunded,
        changes=[
            shape.SaleChange(
                what=note.kind, number=note.short, amount=note.total, reason=note.reason, by=note.by, at=milliseconds(note.issued_at),
                money=[
                    shape.MoneyBack(mode=each.method, amount=each.amount, state=each.state, by_hand=each.provider == "by-hand")
                    for each in money if each.credit_note_id == note.id
                ],
            )
            for note in notes
        ],
        lines_back=[
            LineShare(line_id=bill.lines[position - 1].id, quantity=quantity)
            for position, quantity in (await credit_notes.lines_back(context, paper.id)).items()
        ],
        notes=[
            shape.SaleNote(kind=each.kind, at=milliseconds(each.at), amount=each.amount, details=each.details)
            for each in await checking.of_sale(context, sale)
        ],
        by_hand=list(dict.fromkeys(row.method for row in paid if row.provider == "by-hand" and row.method in ("upi", "card"))),
    )  # fmt: skip


@router.post("/office/sales/{sale}/refund")
@changes(may_void)
async def refund_sale(context: Context, sale: UUID, body: shape.RefundRequest) -> int:
    lines = None if body.lines is None else [(line.line_id, line.quantity) for line in body.lines]
    return (await refunds.refund(context, sale, lines, body.amount, body.reason)).total


@router.post("/office/sales/{sale}/void")
async def void_sale(request: Request, sale: UUID, body: shape.VoidRequest) -> Ok | WrongTry | Locked:
    """Not a command that can be repeated: each request counts as one try with the PIN."""
    async with entered(request, may_void) as context:
        if not await people.has_pin(context, context.person_id):
            raise refused(
                "Set your PIN first, in Settings, Payments."
                if context.is_owner
                else "You have no PIN. Ask the owner to set one."
            )
        check = await pins.check(context, context.person_id, body.pin)
        if check.status == "ok":
            await refunds.void(context, sale, body.reason)
            request.state.changed = context.topics
        return pin_result(check)


@router.post("/office/sales/{sale}/send")
@changes(sees_sales)
async def send_sale(context: Context, sale: UUID, body: shape.SendSale) -> bool:
    """False: it was only written down, because there is no connection to WhatsApp for bills yet."""
    await sending.ebill(context, sale, body.mobile)
    return False


@router.post("/office/sales/{sale}/print")
@changes(sees_sales)
async def print_sale(context: Context, sale: UUID) -> Print:
    return Print(id=await prints.print_now(context, "bill", sale, "counter"))


@router.get("/office/prints/{job}/file", response_class=Response)
async def get_office_print(request: Request, job: UUID) -> Response:
    async with entered(request, office) as context:
        name, content = await prints.file_of(context, job)
    return pdf(name, content)


# ---------- for the accountant
@router.get("/office/sales-export")
@reads(sees_sales)
async def export_sales(
    context: Context, first: Annotated[date, Query(alias="from")], last: Annotated[date, Query(alias="to")]
) -> shape.SalesExport:
    """At most a month, so that the small server never holds a year in its memory. The app asks month by month."""
    if not 0 <= (last - first).days < MOST_DAYS:
        raise refused("Ask for a month or less at a time.")
    outlet = context.outlet_id
    return shape.SalesExport(
        bills=[
            shape.ExportBill(
                number=row.number, day=row.day, at=milliseconds(row.at), place=row.place, modes=row.modes, status=row.status,
                taxable=row.taxable, cgst=row.cgst, sgst=row.sgst, round_off=row.round_off, total=row.total,
                rates=[rate / 50 for rate in row.rates], dishes=row.dishes,
            )
            for row in await listing.to_export(context, outlet, first, last)
        ],
        notes=[
            shape.ExportNote(
                number=row.short, bill=row.bill, day=row.day, at=milliseconds(row.at), what=row.kind, reason=row.reason, by=row.by,
                amount=row.total,
            )
            for row in await listing.credit_notes(context, outlet, first, last)
        ],
        days=[
            shape.DayAmounts(
                day=row.day, taxable=row.taxable, cgst=row.cgst, sgst=row.sgst, round_off=row.round_off, total=row.total
            )
            for row in await figures.by_day(context, Period([outlet], first, last))
        ],
    )  # fmt: skip


@router.post("/office/exports", response_class=Response)
async def note_export(request: Request, body: shape.ExportNews) -> Response:
    async with entered(request, sees_sales) as context:
        await audit.note(
            context,
            "export",
            after={"what": body.what, "format": body.format, "from": str(body.from_), "to": str(body.to)},
        )
    if not body.sheets:
        return Response(status_code=204)
    if any(len(row) != len(sheet.columns) for sheet in body.sheets for row in sheet.rows):
        raise refused("Each row needs as many cells as the table has columns.")
    content = [Table(sheet.name, sheet.columns, sheet.rows) for sheet in body.sheets]
    return pdf(f"{body.title}.pdf", await asyncio.to_thread(tables, body.title, body.subtitle, content))


@router.post("/office/sales-export/send")
@changes(sees_sales)
async def send_to_accountant(context: Context, body: shape.Dates) -> bool:
    """False: it was only written down."""
    await sending.for_accountant(context, body.from_, body.to)
    return False
