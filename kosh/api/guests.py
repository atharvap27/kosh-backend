"""What a guest's own phone may ask. A phone at a table reaches that table only; on the website, its own orders only."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response

from kosh.api import guest_shapes as shape
from kosh.api import guest_views as views
from kosh.api.access import (
    PICKUP_COOKIE,
    VISIT_COOKIE,
    address_of,
    anyone,
    guest,
    pickup_guest,
    set_cookie,
    table_guest,
)
from kosh.api.bill_shapes import DishChoice, PaymentState
from kosh.api.routing import changes, entered, reads
from kosh.core.context import Context
from kosh.core.redis import limit
from kosh.core.secrets import new_key
from kosh.core.times import from_milliseconds, milliseconds
from kosh.counter import here, paying
from kosh.counter.bills import Choice
from kosh.customers import feedback
from kosh.floor import visits
from kosh.guest import pickup, rating, table
from kosh.guest import restaurant as restaurant_now
from kosh.orders import requests

router = APIRouter(prefix="/guest")

VISIT_KEEPS = 24 * 3600
PICKUP_KEEPS = 180 * 24 * 3600


def _choices(dishes: list[DishChoice]) -> list[Choice]:
    return [Choice(each.code, each.size, each.add_ons, each.note, each.quantity) for each in dishes]


def _said(body: shape.Rating) -> feedback.Said:
    return feedback.Said(body.stars, body.reasons, body.words, body.is_public, body.shows_name)


# ---------- the restaurant and its menu
@router.get("/menu")
@reads(guest)
async def get_guest_menu(context: Context) -> shape.GuestMenu:
    return await views.menu(context, await here(context), "table-qr" if context.visit else "website")


@router.get("/restaurant")
@reads(guest)
async def get_guest_restaurant(context: Context) -> shape.GuestRestaurant:
    return views.restaurant(await restaurant_now(context, await here(context)))


@router.get("/reviews")
@reads(guest)
async def get_reviews(context: Context, most: Annotated[int, Query(ge=1, le=5000)] = 30) -> shape.Reviews:
    """What guests said, whatever the stars."""
    guests, stars = await feedback.public_average(context)
    return shape.Reviews(
        guests=guests, stars=stars,
        reviews=[
            shape.Review(
                stars=row.stars, reasons=row.reasons, words=row.words, hidden=row.hidden, name=row.name, day=row.business_day
            )
            for row in await feedback.public(context, most)
        ],
    )  # fmt: skip


# ---------- at a table
@router.post("/scan")
async def scan_table(request: Request, response: Response, body: shape.ScannedCode) -> shape.Scanned | None:
    """Null for a code that no table has. A few wrong ones are a mistake, many are someone who is guessing."""
    address = address_of(request)
    await limit(f"scan:{address}", 120, 60, "Too many tries. Wait a minute.")
    async with entered(request, anyone) as context:
        found = await visits.scan(context, body.code, request.cookies.get(VISIT_COOKIE, ""))
    if found is None:
        await limit(f"wrong-table:{address}", 20, 600, "Too many wrong codes. Ask a waiter.")
        return None
    visit, key = found
    set_cookie(response, request, VISIT_COOKIE, key, VISIT_KEEPS)
    return shape.Scanned(visit=visit)


@router.get("/visit")
@reads(table_guest)
async def get_table_visit(context: Context) -> shape.TableVisit:
    seen = await table.look(context)
    refused = await views.guest_orders(context, [seen.refused] if seen.refused else [])
    waiting = await views.online_orders(context, seen.waiting)
    return shape.TableVisit(
        table=seen.table, waiter=seen.waiter, bills=await views.guest_bills(context, seen.open), waiting=waiting,
        refused=refused[0] if refused else None, call=views.call(seen.call) if seen.call else None,
        placed_at=milliseconds(seen.placed_at), accepted_at=milliseconds(seen.accepted_at),
        paid=(await views.guest_bills(context, [seen.paid]))[0] if seen.paid else None,
        rated=bool(seen.paid and await feedback.rated(context, [seen.paid.id])),
    )  # fmt: skip


@router.post("/visit/orders", status_code=204)
@changes(table_guest)
async def place_table_order(context: Context, body: shape.TableOrder) -> None:
    await table.order(context, _choices(body.dishes), body.note)


@router.post("/visit/bill-request")
@changes(table_guest)
async def ask_for_table_bill(context: Context, body: shape.BillWish) -> bool:
    return await table.ask_for_bill(context, body.pay_by, body.tip)


async def _payment(context: Context, asked: paying.Asked) -> shape.GuestPayment:
    checkout = shape.Checkout(
        key=asked.key_id, order_id=asked.their_order, amount=asked.amount, name=(await here(context)).details.name
    ) if asked.key_id and asked.their_order else None  # fmt: skip
    return shape.GuestPayment(
        id=asked.request, upi_link=asked.link, expires_at=milliseconds(asked.expires), is_by_hand=asked.is_by_hand, checkout=checkout
    )  # fmt: skip


@router.post("/visit/bills/{bill}/payment-requests")
@changes(table_guest)
async def request_table_payment(context: Context, bill: UUID) -> shape.GuestPayment:
    return await _payment(context, await table.ask_for_money(context, bill))


@router.get("/visit/payment-requests/{request_id}")
@reads(table_guest)
async def get_table_payment(context: Context, request_id: UUID) -> PaymentState:
    return PaymentState(status=await table.state_of(context, request_id))


@router.post("/visit/payment-requests/{request_id}/checkout")
@changes(table_guest)
async def finish_table_checkout(context: Context, request_id: UUID, body: shape.CheckoutResult) -> PaymentState:
    return PaymentState(status=await table.checked_out(context, request_id, body.payment, body.signature))


@router.post("/visit/rating", status_code=204)
@changes(table_guest)
async def rate_visit(context: Context, body: shape.Rating) -> None:
    await rating.of_table(context, _said(body))


@router.post("/visit/waiter-call", status_code=204)
@changes(table_guest)
async def call_waiter(context: Context, body: shape.Need) -> None:
    await table.call_waiter(context, body.need)


@router.delete("/visit/waiter-call", status_code=204)
@changes(table_guest)
async def cancel_waiter_call(context: Context) -> None:
    await table.take_back_call(context)


@router.post("/orders/{number}/seen", status_code=204)
@changes(guest)
async def note_refusal_seen(context: Context, number: str) -> None:
    """The guest went on from an order that was refused."""
    await requests.note_seen(context, number)


# ---------- pickup
@router.post("/pickup/phone", status_code=204)
async def remember_phone(request: Request, response: Response) -> None:
    """Gives the phone a key before its first order, so that nobody else can follow that order."""
    await limit(f"pickup-phone:{address_of(request)}", 60, 600, "Too many tries. Wait some minutes.")
    async with entered(request, pickup_guest) as context:
        key = request.cookies[PICKUP_COOKIE] if context.phone else new_key()
    set_cookie(response, request, PICKUP_COOKIE, key, PICKUP_KEEPS)


@router.get("/pickup/orders")
@reads(pickup_guest)
async def get_pickup_orders(context: Context) -> list[shape.GuestOrder]:
    """Those that are not picked up yet, newest first."""
    found = await views.guest_orders(context, await pickup.mine(context))
    return [each for each in found if each.bill is None or each.bill.paid_at is None]


@router.get("/pickup/orders/{number}")
@reads(pickup_guest)
async def get_pickup_order(context: Context, number: str) -> shape.GuestOrder | None:
    found = await pickup.one(context, number)
    return (await views.guest_orders(context, [found]))[0] if found else None


@router.post("/pickup/orders/{number}/rating", status_code=204)
@changes(pickup_guest)
async def rate_pickup(context: Context, number: str, body: shape.Rating) -> None:
    await rating.of_pickup(context, number, _said(body))


def _wish(body: shape.PickupWish) -> pickup.Wish:
    return pickup.Wish(_choices(body.dishes), body.note, body.name, body.mobile, from_milliseconds(body.asked_for))


@router.post("/pickup/drafts")
@changes(pickup_guest)
async def prepare_pickup_order(context: Context, body: shape.PickupWish) -> str:
    """Before the guest pays online. The answer is the number of the order."""
    return await pickup.draft(context, _wish(body))


@router.post("/pickup/orders")
@changes(pickup_guest)
async def place_pickup_order(context: Context, body: shape.PickupWish) -> str:
    """Paid at pickup. An order that is paid online places itself when the money arrives."""
    return await pickup.order(context, _wish(body))


@router.post("/pickup/drafts/{number}/payment-requests")
@changes(pickup_guest)
async def request_pickup_payment(context: Context, number: str) -> shape.GuestPayment:
    return await _payment(context, await pickup.ask_for_money(context, number))


@router.get("/pickup/payment-requests/{request_id}")
@reads(pickup_guest)
async def get_pickup_payment(context: Context, request_id: UUID) -> PaymentState:
    return PaymentState(status=await pickup.state_of(context, request_id))


@router.post("/pickup/payment-requests/{request_id}/checkout")
@changes(pickup_guest)
async def finish_checkout(context: Context, request_id: UUID, body: shape.CheckoutResult) -> PaymentState:
    return PaymentState(status=await pickup.checked_out(context, request_id, body.payment, body.signature))
