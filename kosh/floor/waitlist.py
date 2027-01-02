"""Guests at the door who wait for a table. Who gets which one is planned in kosh.counter.waitlist."""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.core.times import now


async def waiting(context: Context, since: datetime) -> Sequence[Row[Any]]:
    """Whoever came first is first. Groups of an earlier day, whom nobody took off the list, are gone."""
    return await context.tx.all(
        "select id, name, mobile, guests, note, came_at from floor.waiting_groups"
        " where outlet_id = :outlet and state = 'waiting' and came_at >= :since order by came_at, id",
        outlet=context.outlet_id, since=since,
    )  # fmt: skip


async def add(context: Context, group: UUID, *, name: str, mobile: str, guests: int, note: str) -> None:
    await context.tx.run(
        "insert into floor.waiting_groups (id, restaurant_id, outlet_id, name, mobile, guests, note, added_by)"
        " values (:id, :restaurant, :outlet, :name, :mobile, :guests, :note, :person)",
        id=group, restaurant=context.restaurant_id, outlet=context.outlet_id, name=name, mobile=mobile, guests=guests,
        note=note, person=context.person,
    )  # fmt: skip
    context.changed("waitlist")


async def lock(context: Context, group: UUID) -> Row[Any]:
    """Two people who seat the same group at the same moment wait for each other, and the second one is told."""
    row = await context.tx.one(
        "select id, name, mobile, guests, state from floor.waiting_groups where id = :id and outlet_id = :outlet for update",
        id=group, outlet=context.outlet_id,
    )  # fmt: skip
    if row is None:
        raise not_found("This group")
    if row.state == "seated":
        raise refused(f"{row.name} already has a table.")
    return row


async def seated(context: Context, group: UUID, order: UUID) -> None:
    await _end(context, group, "seated", order)


async def left(context: Context, group: UUID) -> None:
    await _end(context, group, "left")


async def _end(context: Context, group: UUID, state: str, order: UUID | None = None) -> None:
    await context.tx.run(
        "update floor.waiting_groups set state = :state, order_id = :order, ended_at = :at, ended_by = :person where id = :id",
        id=group, state=state, order=order, at=now(), person=context.person,
    )  # fmt: skip
    context.changed("waitlist")


async def came_back(context: Context, group: UUID) -> None:
    """They are where they were on the list, as if they had never left."""
    await context.tx.run(
        "update floor.waiting_groups set state = 'waiting', ended_at = null, ended_by = null where id = :id", id=group
    )
    context.changed("waitlist")


async def forget(context: Context, mobile: str) -> None:
    await context.tx.run(
        "update floor.waiting_groups set name = '', mobile = '', note = '' where mobile = :mobile and state <> 'waiting'",
        mobile=mobile,
    )


async def between(context: Context, outlets: Sequence[UUID], zone: str, first: date, last: date) -> Sequence[Row[Any]]:
    """Every group of these days, without who they were. A wait past midnight belongs to the evening before."""
    return await context.tx.all(
        "select guests, state, extract(epoch from ended_at - came_at) / 60 as minutes,"
        " (came_at at time zone :zone - interval '5 hours')::date as day, extract(hour from came_at at time zone :zone)::integer as hour"
        " from floor.waiting_groups where outlet_id = any(:outlets)"
        " and (came_at at time zone :zone - interval '5 hours')::date between :first and :last order by came_at",
        outlets=list(outlets), zone=zone, first=first, last=last,
    )  # fmt: skip
