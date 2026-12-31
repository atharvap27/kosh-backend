"""Turns orders, customers and tickets into what the screens show. Everything is loaded for many bills at once."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Row

from kosh import billing, customers, floor, menu, orders, payments
from kosh.api import bill_shapes as shape
from kosh.api.shapes import PricedOption
from kosh.core.context import Context
from kosh.core.problems import not_found
from kosh.core.times import milliseconds
from kosh.counter import Here
from kosh.counter.bills import least_totals, long_place
from kosh.identity import approvals, devices, people
from kosh.orders import Order


def customer(row: Row[Any]) -> shape.Customer:
    return shape.Customer(
        id=row.id, mobile=row.mobile, name=row.name, visits=row.visits, last_visit=milliseconds(row.last_visit_at),
        likes=", ".join(filter(None, (row.favourite, row.note))) or None, group=row.group_name, points=row.points, offer=row.offer,
    )  # fmt: skip


async def waiting_approvals(context: Context) -> list[shape.WaitingApproval]:
    """What this person can answer, and which bill it is about: they may be far from the till."""
    rows = await approvals.waiting_for(context)
    found = await orders.find(context, _known(row.subject_id for row in rows))
    places = {order.id: await long_place(context, order) for order in found}
    return [
        shape.WaitingApproval(
            id=row.id, reason=row.reason, place=_get(places, row.subject_id), amount=row.amount, asked_by=row.asked_by, device=row.device,
            outlet=row.outlet, asked_at=milliseconds(row.asked_at),
        )
        for row in rows
    ]  # fmt: skip


async def menu_now(context: Context, outlet: Here) -> list[Row[Any]]:
    return list(await menu.sold_now(context, outlet.outlet, outlet.zone, with_gst=outlet.charges_gst))


async def bill(context: Context, order_id: UUID) -> shape.Bill:
    found = await orders.find(context, [order_id])
    if not found or found[0].state in ("cancelled", "joined"):
        raise not_found("This bill")
    return (await bills(context, found))[0]


async def bills(context: Context, found: Sequence[Order]) -> list[shape.Bill]:
    if not found:
        return []
    ids = [order.id for order in found]
    numbers, printed = await billing.numbers_of(context, ids), await billing.current_bills(context, ids)
    paid, parts = await payments.of_orders(context, ids), await billing.parts_of(context, ids)
    tables = await floor.names(
        context, _known(each for order in found for each in (order.table_id, order.moved_from_id))
    )
    names = await people.names(
        context,
        _known(each for order in found for each in (order.captain_id, order.asked_by, order.held_by, order.closed_by)),
    )
    guests = await customers.by_ids(context, _known(order.customer_id for order in found))
    least = await least_totals(context, ids)
    silent = await devices.silent(context, _known(order.till_id for order in found if order.state == "open"))
    return [
        _bill(
            order,
            numbers.get(order.id, ""),
            printed.get(order.id),
            paid[order.id],
            parts[order.id],
            tables,
            names,
            guests,
            silent.get(order.till_id) if order.till_id else None,
            least.get(order.id),
        )
        for order in found
    ]


def _known(ids: Any) -> list[UUID]:
    return list({each for each in ids if each})


def _bill(
    order: Order, number: str, printed: Row[Any] | None, paid: Sequence[Row[Any]], parts: Sequence[billing.Part],
    tables: dict[UUID, str], names: dict[UUID, str], guests: dict[UUID, Row[Any]],
    silent: Row[Any] | None, least: int | None,
) -> shape.Bill:  # fmt: skip
    asked = (
        shape.Asked(
            at=milliseconds(order.asked_at),
            by=_get(names, order.asked_by),
            pay_by=order.asked_pay_by,
            tip=order.asked_tip,
        )
        if order.asked_at
        else None
    )
    held = (
        shape.Held(reason=order.hold_reason or "", at=milliseconds(order.held_at), by=_get(names, order.held_by) or "")
        if order.held_at
        else None
    )
    has_company = order.company_gstin or order.company_name
    company = (
        shape.Company(gstin=order.company_gstin, name=order.company_name, address=order.company_address)
        if has_company
        else None
    )
    # Hundredths of a percent, or paise.
    value = (order.discount_value or 0) / (100 if order.discount_kind == "percent" else 1)
    guest = guests.get(order.customer_id) if order.customer_id else None
    return shape.Bill(
        id=order.id, number=number, kind=order.kind, table_id=_get(tables, order.table_id), moved_from=_get(tables, order.moved_from_id),
        token=order.token, part=order.part, guests=order.guests, captain=_get(names, order.captain_id),
        customer=customer(guest) if guest else None, company=company, ready_at=milliseconds(order.ready_at),
        lines=[bill_line(line) for line in order.lines],
        discount=shape.Discount(kind=order.discount_kind, value=value, reason=order.discount_reason or "") if order.discount_kind else None,
        points_used=order.points_used,
        rules=shape.BillRules(
            rounding=order.rounding, service_charge=order.service_charge / 100, service_charge_gst=order.service_gst / 100,
            points_per_rupee=order.points_for_rupee,
        ),
        online_charge=order.online_charge, opened_at=milliseconds(order.opened_at),
        printed_at=milliseconds(printed.printed_at) if printed else None, asked=asked, hold=held,
        payments=[shape.Payment(mode=row.method, amount=row.counted, tip=row.tip, at=milliseconds(row.at), from_=row.from_name) for row in paid],
        parts=[shape.Part(id=part.id, from_=part.from_name, mode=part.mode, amount=part.amount) for part in parts],
        paid_at=milliseconds(order.closed_at) if order.state == "closed" else None, paid_by=_get(names, order.closed_by),
        unpaid=bool(printed and printed.state == "unpaid"),
        offline_till=shape.OfflineTill(name=silent.name, since=milliseconds(silent.last_seen_at)) if silent else None,
        least_total=least,
    )  # fmt: skip


def _get(names: dict[UUID, str], key: UUID | None) -> str | None:
    return names.get(key) if key else None


def bill_line(line: orders.Line) -> shape.BillLine:
    return shape.BillLine(
        id=line.id, code=line.code, name=line.name, size=line.size, note=line.note, quantity=line.quantity, unit_price=line.unit_price,
        gst=line.gst_rate / 100, kitchen=line.kitchen, ready_at=milliseconds(line.ready_at),
        add_ons=[PricedOption(name=each.name, price=each.price, hindi=each.hindi) for each in line.add_ons],
    )  # fmt: skip


def ticket(row: Row[Any]) -> shape.KitchenTicket:
    change = (
        shape.TicketChange(at=milliseconds(row.changed_at), by=row.changed_by_name or "", reason=row.change_reason)
        if row.changed_at
        else None
    )
    return shape.KitchenTicket(
        id=row.id, kot=row.number, bill_ids=row.orders or [], kind=row.kind, place=row.place, from_=row.asked_by, serve=row.serve, second=row.is_second,
        sent_at=milliseconds(row.sent_at), promised_at=milliseconds(row.promised_at), change=change, finished_at=milliseconds(row.finished_at),
        lines=[shape.KitchenLine.model_validate(line) for line in row.lines], told_at=milliseconds(row.told_at), late=row.is_late,
    )  # fmt: skip
