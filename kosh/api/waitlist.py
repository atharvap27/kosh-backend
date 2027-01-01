"""The waitlist, for the till and the captains' phones: who waits, which table they get, and when."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field, StringConstraints

from kosh.api import views
from kosh.api.access import biller
from kosh.api.bill_shapes import Bill, TableName
from kosh.api.routing import changes, reads
from kosh.api.shapes import Name, OptionalMobile, Shape
from kosh.core.context import Context
from kosh.core.times import milliseconds
from kosh.counter import waitlist
from kosh.floor import waitlist as groups

router = APIRouter()

# Nobody believes "in 17 minutes".
STEP = 5


class WaitingGroup(Shape):
    id: UUID
    name: str
    guests: int
    mobile: str
    note: str
    came_at: int
    # The table that Kosh plans for them. Null if no table is big enough.
    table: str | None
    # Until that table is free, about. 0 is now.
    minutes: int
    why: str


class WaitlistTable(Shape):
    table: str
    seats: int
    state: Literal["free", "eating", "paying"]
    minutes: int


class Waitlist(Shape):
    groups: list[WaitingGroup]
    tables: list[WaitlistTable]
    # How long the next group would wait: 1 person, 2 people, and so on up to the biggest table.
    next_group: list[int]


class Arrival(Shape):
    id: UUID
    name: Name
    mobile: OptionalMobile = ""
    guests: Annotated[int, Field(ge=1, le=500)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=140)] = ""


class GroupSeating(Shape):
    # Of the new bill.
    id: UUID
    table: TableName


class Leaving(Shape):
    # False takes it back.
    left: bool


def about(minutes: float) -> int:
    return max(STEP, STEP * round(minutes / STEP)) if minutes else 0


@router.get("/waitlist")
@reads(biller)
async def get_waitlist(context: Context) -> Waitlist:
    found = await waitlist.now(context)
    plans = found.plans
    return Waitlist(
        groups=[
            WaitingGroup(
                id=each.id, name=each.name, guests=each.guests, mobile=each.mobile, note=each.note, came_at=milliseconds(each.came_at),
                table=plans[each.id].table, minutes=about(plans[each.id].minutes), why=plans[each.id].why,
            )
            for each in found.groups
        ],
        tables=[WaitlistTable(table=each.table, seats=each.seats, state=each.state, minutes=about(each.minutes)) for each in found.spots],
        next_group=[about(each) for each in found.next_group],
    )  # fmt: skip


@router.post("/waitlist", status_code=204)
@changes(biller)
async def add_to_waitlist(context: Context, body: Arrival) -> None:
    await groups.add(context, body.id, name=body.name, mobile=body.mobile, guests=body.guests, note=body.note)


@router.post("/waitlist/{group}/seat")
@changes(biller)
async def seat_group(context: Context, group: UUID, body: GroupSeating) -> Bill:
    await waitlist.seat(context, group, body.id, body.table)
    return await views.bill(context, body.id)


@router.put("/waitlist/{group}/left", status_code=204)
@changes(biller)
async def group_left(context: Context, group: UUID, body: Leaving) -> None:
    await waitlist.leave(context, group, came_back=not body.left)
