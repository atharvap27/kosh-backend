"""Orders from guests' phones, for the counter and the captains, and guests who call a waiter."""

from uuid import UUID

from fastapi import APIRouter

from kosh import kitchen, restaurants
from kosh.api import bill_shapes, guest_views
from kosh.api import guest_shapes as shape
from kosh.api.access import biller, staff, till
from kosh.api.routing import changes, reads
from kosh.core.context import Context
from kosh.core.times import from_milliseconds, milliseconds, now
from kosh.counter import online
from kosh.floor import visits
from kosh.orders import requests

router = APIRouter()


@router.get("/orders/incoming")
@reads(biller)
async def get_incoming_orders(context: Context) -> shape.Incoming:
    settings = await restaurants.online_settings(context, context.outlet_id)
    # Captains get no pickup orders, so they do not see those customers' numbers either.
    waiting = [each for each in await requests.waiting(context, context.outlet_id) if online.may_answer(context, each)]
    return shape.Incoming(
        orders=await guest_views.online_orders(context, waiting), paused=settings.online_paused_at is not None
    )


@router.put("/orders/paused", status_code=204)
@changes(till)
async def pause_online_orders(context: Context, body: shape.Paused) -> None:
    await online.pause(context, body.paused)


@router.post("/orders/last-accepted/undo", status_code=204)
@changes(biller)
async def undo_accept(context: Context) -> None:
    await online.undo(context)


@router.get("/orders/{number}/pickup-times")
@reads(till)
async def get_pickup_times(context: Context, number: str) -> shape.PickupTimes:
    times = await online.pickup_times(context, number)
    return shape.PickupTimes(
        choices=[milliseconds(each) for each in times.choices], suggested=milliseconds(times.suggested),
        open_tickets=times.open_tickets, mains_minutes=times.mains_minutes,
    )  # fmt: skip


@router.post("/orders/{number}/accept")
@changes(biller)
async def accept_order(context: Context, number: str, body: shape.Acceptance) -> shape.Accepted:
    ready_at = from_milliseconds(body.ready_at) if body.ready_at is not None else None
    bill, kot = await online.accept(context, number, ready_at)
    ticket = await kitchen.ticket(context, kot) if kot else None
    items = (
        [bill_shapes.KotItem(name=line["name"], quantity=line["quantity"]) for line in ticket.lines] if ticket else []
    )
    return shape.Accepted(bill_id=bill, kot=bill_shapes.Kot(number=ticket.number, items=items) if ticket else None)


@router.post("/orders/{number}/reject", status_code=204)
@changes(biller)
async def reject_order(context: Context, number: str, body: shape.Rejection) -> None:
    await online.refuse(context, number, body.reason, body.out)


# ---------- calls for a waiter
@router.get("/waiter-calls")
@reads(staff)
async def get_waiter_calls(context: Context) -> list[shape.WaiterCall]:
    return [guest_views.call(row) for row in await visits.calls(context, context.outlet_id)]


@router.post("/waiter-calls/{call}/done", status_code=204)
@changes(staff)
async def finish_waiter_call(context: Context, call: UUID) -> None:
    await visits.finish_call(context, call, now())
