"""The kitchen screen, and what captains do with ready dishes."""

from uuid import UUID

from fastapi import APIRouter, Request

from kosh import kitchen, orders
from kosh.api import bill_shapes as shape
from kosh.api import views
from kosh.api.access import biller, cook, staff
from kosh.api.routing import changes, entered, reads
from kosh.billing import figures
from kosh.core.context import Context
from kosh.core.times import milliseconds, now
from kosh.counter import cooking, here
from kosh.identity import people, pins

router = APIRouter()


@router.get("/kitchen/tickets")
@reads(staff)
async def get_tickets(context: Context) -> list[shape.KitchenTicket]:
    return [views.ticket(row) for row in await kitchen.tickets(context)]


@router.get("/kitchen/summary")
@reads(staff)
async def get_kitchen_summary(context: Context) -> shape.KitchenSummary:
    done, minutes = await kitchen.summary(context, (await here(context)).day)
    return shape.KitchenSummary(done=done, average_minutes=minutes)


@router.get("/kitchen/notes")
@reads(staff)
async def get_notes(context: Context) -> list[shape.KitchenNote]:
    """What the owner wants cooks to keep in mind."""
    today = (await here(context)).opening_day
    return [
        shape.KitchenNote(id=row.id, note=row.note, dishes=row.dishes) for row in await kitchen.notes(context, today)
    ]


@router.get("/kots/{number}")
@reads(staff)
async def get_kot(context: Context, number: int) -> shape.KitchenTicket | None:
    row = await kitchen.ticket(context, number)
    return views.ticket(row) if row else None


@router.post("/kitchen/lines/ready", status_code=204)
@changes(cook, waits=True)
async def mark_ready(context: Context, body: shape.KitchenLines) -> None:
    await cooking.mark(context, [(line.kot, line.line_id) for line in body.lines], ready=True)


@router.post("/kitchen/lines/not-ready", status_code=204)
@changes(cook, waits=True)
async def mark_not_ready(context: Context, body: shape.KitchenLines) -> None:
    await cooking.mark(context, [(line.kot, line.line_id) for line in body.lines], ready=False)


@router.post("/kitchen/tickets/{number}/reopen", status_code=204)
@changes(cook, waits=True)
async def bring_back(context: Context, number: int) -> None:
    await cooking.reopen(context, number)


@router.post("/kitchen/tickets/{number}/seen", status_code=204)
@changes(cook, waits=True)
async def see_cancelled(context: Context, number: int, body: shape.SeenLines) -> None:
    await kitchen.seen(context, number, body.lines, now())
    context.changed("kitchen")


@router.post("/kots/{kot}/told", status_code=204)
@changes(biller, waits=True)
async def tell_kitchen(context: Context, kot: UUID) -> None:
    """Someone said it to the kitchen, because the ticket could not get there."""
    await kitchen.told(context, [kot])


@router.post("/kitchen/lines/served", status_code=204)
@changes(staff, waits=True)
async def serve_dishes(context: Context, body: shape.BillLines) -> None:
    await cooking.carry_out(context, [(line.bill_id, line.line_id) for line in body.lines], served=True)


@router.post("/kitchen/lines/not-served", status_code=204)
@changes(staff, waits=True)
async def unserve_dishes(context: Context, body: shape.BillLines) -> None:
    await cooking.carry_out(context, [(line.bill_id, line.line_id) for line in body.lines], served=False)


@router.get("/captain/shift")
async def get_shift(request: Request) -> shape.Shift:
    async with entered(request, staff) as context:
        day = (await here(context)).day
        tables, dishes = await orders.captain_figures(context, context.person_id, day)
        started = await pins.signed_in_at(context, request.state.session)
        return shape.Shift(
            started_at=milliseconds(started), tables=tables, dishes=dishes, buzz=await people.wants_buzz(context, context.person_id),
            sales=await figures.of_captain(context, context.person_id, day),
        )  # fmt: skip


@router.put("/captain/buzz", status_code=204)
@changes(staff)
async def set_buzz(context: Context, body: shape.Buzz) -> None:
    await people.set_buzz(context, context.person_id, body.buzz)
    context.changed("session")
