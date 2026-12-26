"""Staff in the Back office: who works here, who may open the Back office, and who did what."""

from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query

from kosh.api.access import office_right, owner
from kosh.api.routing import changes, reads
from kosh.api.shapes import Activity, ActivityPage, OfficeAccess, OwnPin, Person, PersonChange
from kosh.core.context import Context
from kosh.core.problems import not_allowed
from kosh.core.times import milliseconds
from kosh.counter import activity, here
from kosh.identity import owners, people

router = APIRouter()
LINES = 100


@router.get("/office/people")
@reads(office_right("roster.manage"))
async def get_people(context: Context) -> list[Person]:
    zone, managers = ZoneInfo((await here(context)).zone), await owners.managers(context)
    return [
        Person(
            id=row.id, name=row.name, role=row.title, mobile=row.mobile, outlet=context.outlet_id,
            joined_on=row.created_at.astimezone(zone).date(), opens_office=row.id in managers,
        )
        for row in await people.people_at(context, context.outlet_id)
    ]  # fmt: skip


@router.put("/people/{person}", status_code=204)
@changes(owner)
async def save_person(context: Context, person: UUID, body: PersonChange) -> None:
    await people.save_person(context, person, body.outlet, body.name, body.role, body.mobile, body.pin)
    context.changed("setup", "staff", "session")


@router.delete("/people/{person}", status_code=204)
@changes(owner)
async def remove_person(context: Context, person: UUID) -> None:
    await people.remove_person(context, person)
    context.changed("setup", "staff", "session")


@router.put("/people/{person}/pin", status_code=204)
@changes(owner)
async def set_pin(context: Context, person: UUID, body: OwnPin) -> None:
    if person == context.person:
        # The owner's own PIN is in Settings.
        raise not_allowed()
    await people.set_pin(context, person, body.pin)
    context.changed("staff", "session")


@router.put("/people/{person}/office-access", status_code=204)
@changes(owner)
async def set_office_access(context: Context, person: UUID, body: OfficeAccess) -> None:
    """Taking it back signs that person out at once."""
    await (owners.let_in if body.allowed else owners.shut_out)(context, person)
    context.changed("staff", "session")


@router.get("/office/activity")
@reads(owner)
async def get_activity(
    context: Context, group: Annotated[activity.Group | None, Query()] = None, before: UUID | None = None
) -> ActivityPage:
    found = await activity.lines(context, group, before, LINES + 1)
    return ActivityPage(
        lines=[
            Activity(
                id=line.id, at=milliseconds(line.at), who=line.who, what=line.what, agreed_by=line.agreed_by,
                place=line.device or ("Back office" if line.who != "Kosh" else ""),
            )
            for line in found[:LINES]
        ],
        more=len(found) > LINES,
    )  # fmt: skip
