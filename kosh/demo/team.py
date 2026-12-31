"""When the people of the sample restaurant worked, and what they are paid."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid7

from kosh import cash
from kosh.core.context import Context
from kosh.counter import Here, here, team
from kosh.demo.history import insert_many
from kosh.demo.ids import demo_id
from kosh.staff import WEEK, last_of, pay

MARKS = {"p": "present", "h": "half", "l": "leave", "a": "absent", "o": "off"}
SHIFTS = {"d": "day", "e": "evening", "o": "off"}


async def load_team(context: Context, data: dict[str, Any]) -> None:
    """Once. A restaurant where the owner entered someone's pay already keeps what it has."""
    if await context.tx.value("select 1 from staff.employments limit 1"):
        return
    everyone = {demo_id("person", each["id"]): each for each in data["team"]["people"]}
    await context.tx.run_each(
        "update identity.people set joined_on = cast(:joined as date) where id = :id and joined_on is null",
        [{"id": person, "joined": date.fromisoformat(each["joinedOn"])} for person, each in everyone.items()],
    )
    advances = {demo_id("person", each["person"]): each for each in data["team"]["advances"]}
    for outlet in data["outlets"]:
        own = replace(context, outlet=demo_id("outlet", outlet["id"]))
        place = await here(own)
        # The owner may have removed someone.
        members = await team.members(own, place)
        found = {row.id: everyone[row.id] for row in members if row.id in everyone}
        await _load_outlet(own, place, found, advances)
        await _pay(own, place, team.workers(members))


async def _load_outlet(
    context: Context, place: Here, people: dict[UUID, dict[str, Any]], advances: dict[UUID, dict[str, Any]]
) -> None:
    tx, today = context.tx, place.opening_day
    here_too = {"restaurant_id": context.restaurant_id, "outlet_id": context.outlet_id}
    same = {"restaurant_id": context.restaurant_id}
    await insert_many(tx, "staff.employments", [
        {**same, "person_id": person, "monthly_pay": each["monthlyPay"], "overtime_pay": each["overtimePay"]} for person, each in people.items()
    ])  # fmt: skip
    marks = [
        {**here_too, "person_id": person, "day": today - timedelta(days=ago), "mark": MARKS[letter], "came_at": None}
        for person, each in people.items()
        for ago, letter in enumerate(each["days"], 1)
    ]
    for person, each in people.items():
        came = place.at - timedelta(minutes=each["cameAgo"]) if each["cameAgo"] is not None else None
        # Early in the morning nobody has come yet.
        if came is None or came >= cash.start_of(today, place.zone, place.day_ends):
            marks.append({**here_too, "person_id": person, "day": today, "mark": each["today"], "came_at": came})
    await insert_many(tx, "staff.attendance", marks)
    monday = today - timedelta(days=today.weekday())
    await insert_many(tx, "staff.shifts_planned", [
        {**here_too, "person_id": person, "day": monday + week * WEEK + timedelta(days=place), "shift": SHIFTS[letter]}
        for person, each in people.items() for week in (-1, 0, 1) for place, letter in enumerate(each["week"])
    ])  # fmt: skip
    await insert_many(tx, "staff.roster_weeks", [
        {**here_too, "monday": monday + week * WEEK, "published_at": place.at} for week in (-1, 0)
    ])  # fmt: skip
    this_month = today.replace(day=1)
    await insert_many(tx, "staff.overtime", [
        {**same, "person_id": person, "month": month, "minutes": 60 * (each["overtimeHours"] * share // last_of(month).day)}
        for person, each in people.items() if each["overtimeHours"]
        for month in (this_month, *_months_before(today))
        for share in [today.day if month == this_month else last_of(month).day]
    ])  # fmt: skip
    last_month = next(_months_before(today))
    await insert_many(tx, "staff.advances", [
        {**same, "id": uuid7(), "person_id": person, "kind": "given", "amount": each["amount"], "day": last_month.replace(day=each["dayOfMonth"]), "at": place.at}
        for person, each in advances.items() if person in people
    ])  # fmt: skip


def _months_before(today: date) -> Iterator[date]:
    """Six, the newest first."""
    month = today
    for _ in range(6):
        month = (month.replace(day=1) - timedelta(days=1)).replace(day=1)
        yield month


async def _pay(context: Context, place: Here, workers: list[pay.Worker]) -> None:
    """The last month is still to be checked. Those before it were paid."""
    _, *older = _months_before(place.opening_day)
    known = await pay.rates(context, [worker.id for worker in workers])
    for month in reversed(older):
        slips = await pay.approve(context, [each for each in workers if each.id in known], month, place.opening_day)
        await pay.mark_paid(context, month, [slip.person for slip in slips or []], None, paid=True)
