"""Bills, tables, customers and prints, for the till and the captains' phones."""

from typing import Literal
from uuid import UUID, uuid7

from fastapi import APIRouter, Request
from fastapi.responses import Response

from kosh import billing, customers, kitchen, menu, messaging, orders
from kosh.api import bill_shapes as shape
from kosh.api import views
from kosh.api.access import biller, check_right, staff, till
from kosh.api.convert import dish, pin_result, staff_member
from kosh.api.routing import changes, entered, reads
from kosh.api.shapes import Locked, StaffMember, WrongTry
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.core.times import milliseconds, now
from kosh.counter import bills, cooking, here, paying, prints
from kosh.identity import approvals, people
from kosh.payments import Proof

router = APIRouter()


# ---------- approvals
@router.get("/till/approvers")
@reads(staff)
async def get_approvers(context: Context, action: shape.Action) -> list[StaffMember]:
    return [staff_member(row) for row in await approvals.approvers(context, action)]


@router.post("/approvals")
async def approve(request: Request, body: shape.ApprovalRequest) -> shape.Approved | WrongTry | Locked:
    """Not a command that can be repeated: each request counts as one try."""
    async with entered(request, staff) as context:
        check, approval = await approvals.approve(
            context, body.person, body.pin, body.action, body.subject, body.amount
        )
        result = pin_result(check)
        return shape.Approved(approval=approval) if approval else result  # type: ignore[return-value]


# ---------- customers
@router.post("/till/customers/find")
async def find_customer(request: Request, body: shape.CustomerNumber) -> shape.Customer | None:
    async with entered(request, staff) as context:
        row = await customers.find(context, body.mobile)
        return views.customer(row) if row else None


@router.post("/till/customers")
@changes(biller)
async def add_customer(context: Context, body: shape.NewCustomer) -> shape.Customer:
    context.changed("customers")
    return views.customer(await customers.add(context, body.mobile, body.name))


@router.get("/till/customers/{customer}/dues")
@reads(staff)
async def get_dues(context: Context, customer: UUID) -> list[shape.Due]:
    dues = await customers.dues(context, customer)
    numbers = await billing.numbers_of(context, [due.order for due in dues])
    return [
        shape.Due(bill_number=numbers.get(due.order, ""), at=milliseconds(due.at), amount=due.amount) for due in dues
    ]


@router.post("/till/customers/{customer}/dues/payments", status_code=204)
@changes(till)
async def pay_dues(context: Context, customer: UUID, body: shape.DuesPayment) -> None:
    await paying.pay_dues(context, customer, body.mode, body.amount, _proof(body.proof))


# ---------- looking at bills
@router.get("/bills")
@reads(staff)
async def get_bills(context: Context, state: Literal["open", "held", "completed"]) -> list[shape.Bill]:
    if state == "completed":
        done = await billing.finished_on(context, context.outlet_id, (await here(context)).day)
        found = {order.id: order for order in await orders.find(context, done)}
        return await views.bills(context, [found[each] for each in done])
    all_open = await orders.open_orders(context, context.outlet_id)
    if state == "held":
        held = [order for order in all_open if order.held_at]
        return await views.bills(
            context, sorted(held, key=lambda order: order.held_at or order.opened_at, reverse=True)
        )
    return await views.bills(context, [order for order in all_open if not order.held_at])


@router.get("/bills/next-number")
@reads(biller)
async def get_next_number(context: Context) -> str:
    return await billing.next_number(context, (await here(context)).series(context.till))


@router.get("/bills/{bill}")
@reads(staff)
async def get_bill(context: Context, bill: UUID) -> shape.Bill:
    return await views.bill(context, bill)


@router.get("/till/tabs")
@reads(till)
async def get_tabs(context: Context) -> list[shape.Bill]:
    shown = await orders.tabs(context)
    found = {order.id: order for order in await orders.find(context, shown)}
    return await views.bills(context, [found[each] for each in shown])


@router.put("/till/tabs/{bill}", status_code=204)
@changes(till)
async def show_tab(context: Context, bill: UUID) -> None:
    await orders.lock(context, bill)
    await orders.show_tab(context, bill)
    context.changed("bills")


@router.get("/bills/{bill}/suggestion")
@reads(staff)
async def get_suggestion(context: Context, bill: UUID) -> shape.Suggestion | None:
    """Dishes that guests often had together with the dearest one on this bill."""
    found = await orders.find(context, [bill])
    if not found:
        return None
    ordered = {line.dish_id for line in found[0].lines}
    now_sold = {row.id: row for row in await views.menu_now(context, await here(context)) if not row.out_since}
    for line in sorted(found[0].lines, key=lambda line: -line.unit_price)[:4]:
        often = [
            each
            for each in await billing.often_with(context, line.dish_id, 6)
            if each in now_sold and each not in ordered
        ]
        if often:
            return shape.Suggestion(dish_name=line.name, dishes=[dish(now_sold[each]) for each in often[:3]])
    return None


@router.get("/bills/{bill}/hint")
@reads(staff)
async def get_hint(context: Context, bill: UUID) -> str | None:
    return await cooking.hint(context, bill, await here(context))


# ---------- changing bills
@router.post("/bills")
@changes(biller)
async def start_bill(context: Context, body: shape.NewBill) -> shape.Bill:
    await bills.start(context, body.id, body.kind, _choice(body.first) if body.first else None)
    return await views.bill(context, body.id)


@router.delete("/bills/{bill}", status_code=204)
@changes(biller)
async def remove_empty_bill(context: Context, bill: UUID) -> None:
    await bills.remove_empty(context, bill)


@router.post("/bills/{bill}/lines")
@changes(biller)
async def add_dish(context: Context, bill: UUID, body: shape.DishChoice) -> shape.Bill:
    await bills.add_dish(context, bill, _choice(body))
    return await views.bill(context, bill)


@router.put("/bills/{bill}/lines/{line}")
@changes(biller)
async def change_dish(context: Context, bill: UUID, line: UUID, body: shape.DishChoice) -> shape.Bill:
    await bills.change_dish(context, bill, line, _choice(body))
    return await views.bill(context, bill)


@router.put("/bills/{bill}/lines/{line}/quantity")
@changes(biller)
async def set_quantity(context: Context, bill: UUID, line: UUID, body: shape.NewQuantity) -> shape.Bill | None:
    """Null when a bill without a table is empty and closed by itself."""
    return await views.bill(context, bill) if await bills.set_quantity(context, bill, line, body.quantity) else None


@router.post("/bills/{bill}/lines/{line}/cancel")
@changes(biller)
async def cancel_dish(context: Context, bill: UUID, line: UUID, body: shape.DishCancellation) -> shape.Bill:
    await bills.cancel_dish(context, bill, line, body.quantity, body.reason, body.wasted)
    return await views.bill(context, bill)


@router.put("/bills/{bill}/customer")
@changes(biller)
async def set_customer(context: Context, bill: UUID, body: shape.BillCustomer) -> shape.Bill:
    company = bills.Company(**body.company.model_dump()) if body.company else bills.Company()
    await bills.set_customer(context, bill, body.customer, body.use_points, company)
    return await views.bill(context, bill)


@router.put("/bills/{bill}/discount")
@changes(biller)
async def set_discount(context: Context, bill: UUID, body: shape.NewDiscount) -> shape.Bill:
    limit = (await here(context)).details.discount_limit
    if body.discount:
        # Half a percent is 50 hundredths of a percent.
        value = round(body.discount.value * 100) if body.discount.kind == "percent" else round(body.discount.value)
        await bills.set_discount(context, bill, body.discount.kind, value, body.discount.reason, limit)
    else:
        await bills.set_discount(context, bill, None, 0, "", limit)
    return await views.bill(context, bill)


@router.put("/bills/{bill}/service-charge")
@changes(biller)
async def set_service_charge(context: Context, bill: UUID, body: shape.NewServiceCharge) -> shape.Bill:
    is_offered = (await here(context)).details.service_charge
    await bills.set_service_charge(context, bill, body.percent, is_offered=is_offered)
    return await views.bill(context, bill)


@router.put("/bills/{bill}/place")
@changes(biller)
async def set_place(context: Context, bill: UUID, body: shape.Place) -> shape.Bill:
    await bills.set_place(context, bill, body.table, body.guests)
    return await views.bill(context, bill)


@router.post("/bills/{bill}/hold")
@changes(till)
async def hold_bill(context: Context, bill: UUID, body: shape.Because) -> shape.Bill:
    await bills.hold(context, bill, body.reason)
    return await views.bill(context, bill)


@router.post("/bills/{bill}/resume")
@changes(till)
async def resume_bill(context: Context, bill: UUID) -> shape.Bill:
    await bills.resume(context, bill)
    return await views.bill(context, bill)


@router.post("/bills/{bill}/cancel", status_code=204)
@changes(till)
async def cancel_bill(context: Context, bill: UUID, body: shape.Because) -> None:
    await bills.cancel(context, bill, body.reason)


@router.post("/bills/{bill}/kots")
@changes(biller)
async def send_to_kitchen(context: Context, bill: UUID, body: shape.SendingTime) -> shape.Kot | None:
    number = await bills.send(context, bill, body.when)
    ticket = await kitchen.ticket(context, number) if number else None
    if ticket is None:
        return None
    items = [shape.KotItem(name=line["name"], quantity=line["quantity"]) for line in ticket.lines]
    return shape.Kot(number=ticket.number, items=items)


@router.post("/bills/{bill}/split")
@changes(biller)
async def split_bill(context: Context, bill: UUID, body: shape.Split) -> list[shape.Bill]:
    made = await bills.split(
        context, bill, [[(each.line_id, each.quantity) for each in group] for group in body.groups]
    )
    found = {order.id: order for order in await orders.find(context, made)}
    return await views.bills(context, [found[each] for each in made])


@router.post("/bills/{bill}/merge")
@changes(biller)
async def merge_bills(context: Context, bill: UUID, body: shape.MergeInto) -> shape.Bill:
    await bills.merge(context, bill, body.bill)
    return await views.bill(context, body.bill)


@router.post("/bills/{bill}/bill-request")
@changes(biller)
async def ask_for_bill(context: Context, bill: UUID) -> shape.Bill:
    await bills.ask_for_bill(context, bill)
    return await views.bill(context, bill)


@router.delete("/bills/{bill}/bill-request")
@changes(biller)
async def stop_asking_for_bill(context: Context, bill: UUID) -> shape.Bill:
    await bills.stop_asking(context, bill)
    return await views.bill(context, bill)


# ---------- tables
@router.post("/tables/{table}/seat")
@changes(biller)
async def seat_guests(context: Context, table: str, body: shape.Seating) -> shape.Bill:
    await bills.seat(context, body.id, table, body.guests, body.captain, body.customer)
    return await views.bill(context, body.id)


@router.post("/tables/{table}/move", status_code=204)
@changes(biller)
async def move_table(context: Context, table: str, body: shape.MoveTo) -> None:
    await bills.move(context, table, body.table)


# ---------- money and paper
@router.put("/bills/{bill}/parts")
@changes(biller)
async def set_parts(context: Context, bill: UUID, body: shape.Parts) -> shape.Bill:
    parts = [billing.Part(uuid7(), part.from_, part.mode, part.amount) for part in body.parts]
    await paying.save_parts(context, bill, parts)
    return await views.bill(context, bill)


@router.post("/bills/{bill}/payments")
@changes(biller)
async def record_payment(context: Context, bill: UUID, body: shape.ReceivedMoney) -> shape.Bill:
    await paying.record(context, bill, body.mode, body.amount, body.part_id, _proof(body.proof), body.request)
    return await views.bill(context, bill)


@router.post("/bills/{bill}/unpaid", status_code=204)
@changes(till)
async def mark_unpaid(context: Context, bill: UUID, body: shape.Because) -> None:
    await paying.mark_unpaid(context, bill, body.reason)


@router.post("/bills/{bill}/ebill")
@changes(biller)
async def send_ebill(context: Context, bill: UUID, body: shape.SendTo) -> bool:
    """False: it was only written down, because there is no connection to WhatsApp for bills yet."""
    if not await orders.find(context, [bill]):
        raise not_found("This bill")
    printed = await billing.current_bill(context, bill)
    if printed is None or printed.state == "printed":
        raise refused("This bill is not paid yet.")
    text = f"{printed.seller_name}: bill {printed.number}, {prints.money(printed.total)}. Thank you."
    await messaging.write_down(context, "e-bill", printed.id, body.mobile, text)
    return False


@router.post("/prints")
@changes(staff)
async def print_paper(context: Context, body: shape.PrintWish) -> shape.Print:
    subject = body.bill if body.kind == "bill" else body.number
    if subject is None:
        raise refused("Choose what to print.")
    if body.kind != "kot" and "bill.make" not in await people.rights_of(context, context.person_id):
        raise refused("Your role may not print this.")
    return shape.Print(id=await prints.print_now(context, body.kind, subject, body.printer))


@router.get("/prints/{job}/file", response_class=Response)
async def get_print(request: Request, job: UUID) -> Response:
    async with entered(request, staff) as context:
        name, content = await prints.file_of(context, job)
    return Response(
        content, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


# ---------- out of stock
@router.put("/dishes/{code}/stock", status_code=204)
@changes(staff)
async def set_stock(context: Context, code: int, body: shape.Stock) -> None:
    await check_right(context, context.person_id, "dish.out")
    until = {"today": (await here(context)).ends_at, "one-hour": now() + bills.HOUR, "by-hand": None}[body.back]
    await menu.set_out(
        context, context.outlet_id, code, None if body.in_stock else now(), None if body.in_stock else until
    )
    context.changed("menu")


def _choice(choice: shape.DishChoice) -> bills.Choice:
    return bills.Choice(choice.code, choice.size, choice.add_ons, choice.note, choice.quantity)


def _proof(proof: shape.ProofShape) -> Proof:
    return Proof(proof.reference, proof.card_last4, proof.approval_code)
