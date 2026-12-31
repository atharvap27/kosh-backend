"""Turns orders from phones into what the screens show, and leaves out what is not a guest's business."""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Row

from kosh import billing, floor, orders
from kosh.api import guest_shapes as shape
from kosh.api import views
from kosh.api.bill_shapes import Bill, BillRules
from kosh.api.convert import dish
from kosh.assistant.ideas.deciding import suggested_with
from kosh.core.context import Context
from kosh.core.times import milliseconds
from kosh.counter import Here
from kosh.customers import feedback
from kosh.guest import Restaurant, dishes
from kosh.menu import Channel
from kosh.orders import Order
from kosh.orders.requests import Request
from kosh.payments import refunds


# ---------- the restaurant and its menu
async def menu(context: Context, outlet: Here, channel: Channel) -> shape.GuestMenu:
    sold, together = await dishes(context, outlet, channel), await billing.goes_together(context, outlet.outlet)
    for own, other in (await suggested_with(context, outlet.opening_day, on_the_guest_menu=True)).items():
        together[own] = [other, *(each for each in together.get(own, []) if each != other)]
    codes = {row.id: row.code for row in sold}
    return shape.GuestMenu(
        dishes=[
            shape.GuestDish(
                **dict(dish(row)), hindi=row.name_hindi, description=row.description, description_hindi=row.description_hindi,
                photo=f"/api/files/{row.photo_id}" if row.photo_id else None, goes_with=[codes[each] for each in together.get(row.id, []) if each in codes][:3],
            )
            for row in sold
        ],
        categories=[shape.Category(name=name, hindi=hindi) for name, hindi in {row.category: row.category_hindi for row in sold}.items()],
    )  # fmt: skip


def restaurant(now: Restaurant) -> shape.GuestRestaurant:
    details, address = now.details, now.details.address.rstrip()
    # The area code is only for letters.
    if address[-6:].isdecimal():
        address = address[:-6].rstrip(" ,")
    return shape.GuestRestaurant(
        name=details.name, outlet=details.outlet, outlet_hindi=details.outlet, address=address, phone=details.phone,
        open=now.is_open, opens_at=milliseconds(now.opening.opens), closes_at=milliseconds(now.opening.closes),
        paused=now.is_paused, pay_online=now.pays_online, online_charge=now.online_charge / 100, ways=now.ways,
        rules=BillRules(
            rounding=now.rules.rounding, service_charge=0, service_charge_gst=now.rules.service_gst / 100,
            points_per_rupee=now.rules.points_for_rupee,
        ),
        pickup=shape.PickupHours(
            open=now.pickup.is_open, from_=milliseconds(now.pickup.opens), until=milliseconds(now.pickup.last),
            times=[milliseconds(each) for each in now.pickup.times],
        ),
        rating=shape.Average(guests=now.rated[0], stars=now.rated[1]) if now.rated[0] else None,
        google_link=now.google_link or None,
    )  # fmt: skip


# ---------- orders
async def online_orders(context: Context, requests: Sequence[Request]) -> list[shape.OnlineOrder]:
    """For whoever answers them."""
    tables = await floor.names(context, [each.table_id for each in requests if each.table_id])
    return [_online_order(each, tables.get(each.table_id) if each.table_id else None) for each in requests]


def _online_order(request: Request, table: str | None) -> shape.OnlineOrder:
    return shape.OnlineOrder(
        id=request.number, source=request.source, table_id=table, customer_name=request.customer_name or None,
        mobile=request.mobile or None, lines=[views.bill_line(line) for line in request.lines], note=request.note or None,
        asked_for=milliseconds(request.asked_for), prepaid=request.prepaid, online_charge=request.online_charge,
        placed_at=milliseconds(request.placed_at) or 0,
        rules=BillRules(
            rounding=request.rounding, service_charge=0, service_charge_gst=request.service_gst / 100,
            points_per_rupee=request.points_for_rupee,
        ),
    )  # fmt: skip


async def guest_orders(context: Context, requests: Sequence[Request]) -> list[shape.GuestOrder]:
    """For the guest who placed them, with what came of each."""
    found = await orders.find(context, list({each.order_id for each in requests if each.order_id}))
    bills = {bill.id: bill for bill in await guest_bills(context, found)}
    refunded = await refunds.numbers_of(context, [each.id for each in requests if each.state == "refused"])
    rated = await feedback.rated(context, list(bills))
    return [
        shape.GuestOrder(
            order=order.model_copy(update={"mobile": None}),
            answer=_answer(request, refunded.get(request.id)),
            bill=bills.get(request.order_id) if request.order_id else None,
            rated=request.order_id in rated,
        )
        for request, order in zip(requests, await online_orders(context, requests), strict=True)
    ]


def _answer(request: Request, refund: str | None) -> shape.Yes | shape.No | None:
    at = milliseconds(request.answered_at) or 0
    if request.state == "accepted" and request.order_id:
        return shape.Yes(at=at, bill_id=request.order_id)
    if request.state == "refused":
        return shape.No(at=at, reason=request.reason, out=request.dishes_out, refund_number=refund)
    return None


# ---------- bills
async def guest_bills(context: Context, found: Sequence[Order]) -> list[Bill]:
    return [_for_guest(bill) for bill in await views.bills(context, found)]


def _for_guest(bill: Bill) -> Bill:
    """Dishes that the kitchen has, without what staff write to each other and without anyone's number or points."""
    first = bill.customer.name.split(" ")[0] if bill.customer else ""
    customer = bill.customer and bill.customer.model_copy(
        update={"mobile": "", "name": first, "visits": 0, "last_visit": None, "likes": None, "points": 0, "offer": None}
    )
    return bill.model_copy(
        update={
            "lines": [line for line in bill.lines if line.kitchen != "not-sent"], "customer": customer, "company": None,
            "captain": None, "asked": bill.asked and bill.asked.model_copy(update={"by": None}), "hold": None, "paid_by": None,
        }
    )  # fmt: skip


def call(row: Row[Any]) -> shape.WaiterCall:
    return shape.WaiterCall(id=row.id, table_id=row.table_name, need=row.need, at=milliseconds(row.at))
