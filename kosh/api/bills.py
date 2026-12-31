"""Bills, tables, customers and prints, for the till and the captains' phones."""

from typing import Literal
from uuid import UUID, uuid7

from fastapi import APIRouter, Request
from fastapi.responses import Response

from kosh import billing, customers, kitchen, menu, orders
from kosh.api import bill_shapes as shape
from kosh.api import views
from kosh.api.access import biller, check_right, staff, till
from kosh.api.convert import dish, pdf, pin_result, staff_member
from kosh.api.routing import changes, entered, reads
from kosh.api.shapes import Locked, StaffMember, WrongTry
from kosh.assistant.ideas.deciding import suggested_with
from kosh.billing.sums import TaxPart, Totals
from kosh.core.context import Context
from kosh.core.problems import refused
from kosh.core.times import from_milliseconds, milliseconds, now
from kosh.counter import bills, cooking, here, paying, prints, sending, settling
from kosh.identity import approvals, people
from kosh.orders import AddOn, Share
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


@router.post("/approvals/requests", status_code=204)
@changes(staff)
async def ask_managers(context: Context, body: shape.ApprovalQuestion) -> None:
    await approvals.ask(context, body.id, body.action, body.subject, body.amount, body.reason)


@router.get("/approvals/requests/{request_id}")
@reads(staff)
async def get_answer(context: Context, request_id: UUID) -> shape.ApprovalAnswer:
    row = await approvals.answer_to(context, request_id)
    return shape.ApprovalAnswer(state=row.state, by=row.name, person=row.decided_by, approval=row.approval_id)


@router.delete("/approvals/requests/{request_id}", status_code=204)
@changes(staff)
async def withdraw_question(context: Context, request_id: UUID) -> None:
    await approvals.withdraw(context, request_id)


@router.get("/approvals/waiting")
@reads(staff)
async def get_waiting_approvals(context: Context) -> list[shape.WaitingApproval]:
    return await views.waiting_approvals(context)


@router.post("/approvals/requests/{request_id}/answer", status_code=204)
@changes(staff)
async def answer_question(context: Context, request_id: UUID, body: shape.Decision) -> None:
    await approvals.decide(context, request_id, agreed=body.agreed)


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
    place = await here(context)
    now_sold = {row.id: row for row in await views.menu_now(context, place) if not row.out_since}
    approved = await suggested_with(context, place.opening_day)
    for line in found[0].lines:
        other = approved.get(line.dish_id)
        if other in now_sold and other not in ordered:
            return shape.Suggestion(dish_name=line.name, dishes=[dish(now_sold[other])])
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
@changes(biller, waits=True)
async def start_bill(context: Context, body: shape.NewBill) -> shape.Bill:
    await bills.start(context, body.id, body.kind, _choice(body.first) if body.first else None, body.token)
    return await views.bill(context, body.id)


@router.delete("/bills/{bill}", status_code=204)
@changes(biller, waits=True)
async def remove_empty_bill(context: Context, bill: UUID) -> None:
    await bills.remove_empty(context, bill)


@router.post("/bills/{bill}/lines")
@changes(biller, waits=True)
async def add_dish(context: Context, bill: UUID, body: shape.DishChoice) -> shape.Bill:
    await bills.add_dish(context, bill, _choice(body))
    return await views.bill(context, bill)


@router.put("/bills/{bill}/lines/{line}")
@changes(biller, waits=True)
async def change_dish(context: Context, bill: UUID, line: UUID, body: shape.DishChoice) -> shape.Bill:
    await bills.change_dish(context, bill, line, _choice(body))
    return await views.bill(context, bill)


@router.put("/bills/{bill}/lines/{line}/quantity")
@changes(biller, waits=True)
async def set_quantity(context: Context, bill: UUID, line: UUID, body: shape.NewQuantity) -> shape.Bill | None:
    """Null when a bill without a table is empty and closed by itself."""
    is_open = await bills.set_quantity(context, bill, line, body.quantity, body.extra)
    return await views.bill(context, bill) if is_open else None


@router.post("/bills/{bill}/lines/{line}/cancel")
@changes(biller, waits=True)
async def cancel_dish(context: Context, bill: UUID, line: UUID, body: shape.DishCancellation) -> shape.Bill:
    await bills.cancel_dish(context, bill, line, body.quantity, body.reason, body.wasted, body.left)
    return await views.bill(context, bill)


@router.put("/bills/{bill}/customer")
@changes(biller, waits=True)
async def set_customer(context: Context, bill: UUID, body: shape.BillCustomer) -> shape.Bill:
    company = bills.Company(**body.company.model_dump()) if body.company else bills.Company()
    await bills.set_customer(context, bill, body.customer, body.use_points, company)
    return await views.bill(context, bill)


@router.put("/bills/{bill}/discount")
@changes(biller, waits=True)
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
@changes(biller, waits=True)
async def set_service_charge(context: Context, bill: UUID, body: shape.NewServiceCharge) -> shape.Bill:
    is_offered = (await here(context)).details.service_charge
    await bills.set_service_charge(context, bill, body.percent, is_offered=is_offered)
    return await views.bill(context, bill)


@router.put("/bills/{bill}/place")
@changes(biller, waits=True)
async def set_place(context: Context, bill: UUID, body: shape.Place) -> shape.Bill:
    await bills.set_place(context, bill, body.table, body.guests, body.token)
    return await views.bill(context, bill)


@router.post("/bills/{bill}/hold")
@changes(till, waits=True)
async def hold_bill(context: Context, bill: UUID, body: shape.Because) -> shape.Bill:
    await bills.hold(context, bill, body.reason)
    return await views.bill(context, bill)


@router.post("/bills/{bill}/resume")
@changes(till, waits=True)
async def resume_bill(context: Context, bill: UUID) -> shape.Bill:
    await bills.resume(context, bill)
    return await views.bill(context, bill)


@router.post("/bills/{bill}/cancel", status_code=204)
@changes(till, waits=True)
async def cancel_bill(context: Context, bill: UUID, body: shape.Because) -> None:
    await bills.cancel(context, bill, body.reason)


@router.post("/bills/{bill}/kots")
@changes(biller, waits=True)
async def send_to_kitchen(context: Context, bill: UUID, body: shape.SendingTime) -> shape.Kot | None:
    number = await bills.send(context, bill, bills.Sending(body.when, body.kot, _onto(body.lines)))
    ticket = await kitchen.ticket(context, number) if number else None
    if ticket is None:
        return None
    items = [shape.KotItem(name=line["name"], quantity=line["quantity"]) for line in ticket.lines]
    return shape.Kot(number=ticket.number, items=items)


@router.post("/bills/{bill}/split")
@changes(biller, waits=True)
async def split_bill(context: Context, bill: UUID, body: shape.Split) -> list[shape.Bill]:
    groups = [[Share(each.line_id, each.quantity, each.new) for each in group] for group in body.groups]
    made = await bills.split(context, bill, groups, body.ids)
    found = {order.id: order for order in await orders.find(context, made)}
    return await views.bills(context, [found[each] for each in made])


@router.post("/bills/{bill}/merge")
@changes(biller, waits=True)
async def merge_bills(context: Context, bill: UUID, body: shape.MergeInto) -> shape.Bill:
    await bills.merge(context, bill, body.bill, _onto(body.lines))
    return await views.bill(context, body.bill)


@router.post("/bills/{bill}/bill-request")
@changes(biller, waits=True)
async def ask_for_bill(context: Context, bill: UUID) -> shape.Bill:
    await bills.ask_for_bill(context, bill)
    return await views.bill(context, bill)


@router.delete("/bills/{bill}/bill-request")
@changes(biller, waits=True)
async def stop_asking_for_bill(context: Context, bill: UUID) -> shape.Bill:
    await bills.stop_asking(context, bill)
    return await views.bill(context, bill)


@router.post("/bills/{bill}/take-over")
@changes(till)
async def take_over_bill(context: Context, bill: UUID) -> shape.Bill:
    """From a till that does not answer. Only then can this one print it and take the money."""
    await bills.take_over(context, bill)
    return await views.bill(context, bill)


# ---------- tables
@router.post("/tables/{table}/seat")
@changes(biller, waits=True)
async def seat_guests(context: Context, table: str, body: shape.Seating) -> shape.Bill:
    await bills.seat(context, body.id, table, body.guests, body.captain, body.customer)
    return await views.bill(context, body.id)


@router.post("/tables/{table}/move", status_code=204)
@changes(biller, waits=True)
async def move_table(context: Context, table: str, body: shape.MoveTo) -> None:
    await bills.move(context, table, body.table)


# ---------- money and paper
@router.put("/bills/{bill}/parts")
@changes(biller, waits=True)
async def set_parts(context: Context, bill: UUID, body: shape.Parts) -> shape.Bill:
    parts = [billing.Part(part.id or uuid7(), part.from_, part.mode, part.amount) for part in body.parts]
    await paying.save_parts(context, bill, parts)
    return await views.bill(context, bill)


@router.post("/bills/{bill}/payments")
@changes(biller, waits=True)
async def record_payment(context: Context, bill: UUID, body: shape.ReceivedMoney) -> shape.Bill:
    sent = bills.Sending(kot=body.kot, onto=_onto(body.lines))
    paper = _paper(body.paper) if body.paper else None
    paid = await settling.pay(
        context, bill, body.mode, body.amount, body.part_id, _proof(body.proof), body.request, sent, paper, body.tip
    )
    return await views.bill(context, paid)


@router.post("/bills/{bill}/unpaid", status_code=204)
@changes(till, waits=True)
async def mark_unpaid(context: Context, bill: UUID, body: shape.Because) -> None:
    await paying.mark_unpaid(context, bill, body.reason)


@router.post("/bills/{bill}/ebill")
@changes(biller, waits=True)
async def send_ebill(context: Context, bill: UUID, body: shape.SendTo) -> bool:
    """False: it was only written down, because there is no connection to WhatsApp for bills yet."""
    await sending.ebill(context, bill, body.mobile)
    return False


@router.post("/prints")
@changes(staff, waits=True)
async def print_paper(context: Context, body: shape.PrintWish) -> shape.Print:
    subject = body.bill if body.kind == "bill" else body.kot or body.number
    if subject is None:
        raise refused("Choose what to print.")
    if body.kind != "kot" and "bill.make" not in await people.rights_of(context, context.person_id):
        raise refused("Your role may not print this.")
    paper = _paper(body.paper) if body.paper else None
    return shape.Print(id=await prints.print_now(context, body.kind, subject, body.printer, body.id, paper))


@router.get("/prints/{job}/file", response_class=Response)
async def get_print(request: Request, job: UUID) -> Response:
    async with entered(request, staff) as context:
        name, content = await prints.file_of(context, job)
    return pdf(name, content)


# ---------- out of stock
@router.put("/dishes/{code}/stock", status_code=204)
@changes(staff, waits=True)
async def set_stock(context: Context, code: int, body: shape.Stock) -> None:
    await check_right(context, context.person_id, "dish.out")
    until = {"today": (await here(context)).ends_at, "one-hour": now() + bills.HOUR, "by-hand": None}[body.back]
    await menu.set_out(
        context, context.outlet_id, code, None if body.in_stock else now(), None if body.in_stock else until
    )
    context.changed("menu")


def _choice(choice: shape.DishChoice) -> bills.Choice:
    return bills.Choice(
        choice.code, choice.size, choice.add_ons, choice.note, choice.quantity, choice.line, choice.price,
        None if choice.gst is None else round(choice.gst * 100),
    )  # fmt: skip


def _onto(lines: list[shape.Joined] | None) -> dict[UUID, UUID] | None:
    return None if lines is None else {each.line_id: each.onto for each in lines}


def _paper(paper: shape.Paper) -> settling.Paper:
    lines = tuple(
        settling.PaperLine(
            bills.Choice(line.code, line.size, tuple(each.name for each in line.add_ons), line.note, line.quantity, line.id, line.unit_price, round(line.gst * 100)),
            line.id, tuple(AddOn(each.name, each.price, each.hindi) for each in line.add_ons), line.kitchen,
        )
        for line in paper.lines
    )  # fmt: skip
    off, rules, sums = paper.discount, paper.rules, paper.totals
    discount = (
        (off.kind, round(off.value * 100) if off.kind == "percent" else round(off.value), off.reason) if off else None
    )
    company = bills.Company(**paper.company.model_dump()) if paper.company else bills.Company()
    taxes = tuple(TaxPart(round(tax.rate * 100), tax.taxable, tax.half) for tax in sums.taxes)
    totals = Totals(
        sums.subtotal, sums.discount, sums.points, sums.service_charge, sums.online_charge, sums.taxable, taxes, sums.half_tax,
        sums.round_off, sums.total,
    )  # fmt: skip
    return settling.Paper(
        kind=paper.kind, table=paper.table_id, token=paper.token, guests=paper.guests, opened_at=from_milliseconds(paper.opened_at),
        lines=lines, rounding=rules.rounding, service_gst=round(rules.service_charge_gst * 100), points_for_rupee=rules.points_per_rupee,
        discount=discount, points_used=paper.points_used, service_charge=round(rules.service_charge * 100),
        online_charge=paper.online_charge, customer=paper.customer, company=company, totals=totals,
    )  # fmt: skip


def _proof(proof: shape.ProofShape) -> Proof:
    return Proof(proof.reference, proof.card_last4, proof.approval_code)
