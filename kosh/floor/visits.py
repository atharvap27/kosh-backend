"""Guests at a table: the visit of each phone that scanned the QR code, and calls for a waiter."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found
from kosh.core.secrets import digest, new_key

VISIT_LASTS = timedelta(hours=4)
# After the bill is paid, for a last look or one more coffee. Then the phone has to scan the code again.
STAYS_AFTER_PAYING = timedelta(minutes=30)


# ---------- visits
async def scan(context: Context, code: str, key: str) -> tuple[UUID, str] | None:
    """The visit and the phone's key for it. Scanning again at the same table goes on with the same visit."""
    table: UUID | None = await context.tx.value("select floor.enter_by_code(:code)", code=code)
    if table is None:
        return None
    await _entered(context)
    known: UUID | None = await context.tx.value(
        "select id from floor.table_visits where key_hash = :key and table_id = :table and ends_at > now()",
        key=digest(key), table=table,
    )  # fmt: skip
    if known:
        await go_on(context, known)
        return known, key
    visit, key = uuid7(), new_key()
    await context.tx.run(
        "insert into floor.table_visits (id, restaurant_id, outlet_id, table_id, key_hash, ends_at)"
        " select :id, restaurant_id, outlet_id, id, :key, now() + :lasts from floor.tables where id = :table",
        id=visit, key=digest(key), table=table, lasts=VISIT_LASTS,
    )  # fmt: skip
    return visit, key


async def enter(context: Context, key: str) -> Row[Any] | None:
    """The visit of a phone, as long as it lasts."""
    found = await context.tx.value("select floor.enter_by_visit(:key)", key=digest(key))
    if found is None:
        return None
    await _entered(context)
    return await visit(context, found)


async def _entered(context: Context) -> None:
    context.restaurant = UUID(await context.tx.value("select current_setting('kosh.restaurant')"))


async def visit(context: Context, visit_id: UUID) -> Row[Any] | None:
    return await context.tx.one(
        "select v.id, v.outlet_id, v.table_id, v.started_at, t.name as table_name from floor.table_visits v"
        " join floor.tables t on t.id = v.table_id where v.id = :id and v.ends_at > now()",
        id=visit_id,
    )


async def go_on(context: Context, visit_id: UUID) -> None:
    await context.tx.run(
        "update floor.table_visits set ends_at = now() + :lasts where id = :id", id=visit_id, lasts=VISIT_LASTS
    )


async def paid(context: Context, table: UUID) -> None:
    """Whoever ate here should not order from home later."""
    await context.tx.run(
        "update floor.table_visits set ends_at = least(ends_at, now() + :stays) where table_id = :table and ends_at > now()",
        table=table, stays=STAYS_AFTER_PAYING,
    )  # fmt: skip


async def follow(context: Context, old: UUID, new: UUID) -> None:
    """The guests sat down at another table. Their phones and their call go with them."""
    await context.tx.run(
        "update floor.table_visits set table_id = :new where table_id = :old and ends_at > now()", old=old, new=new
    )
    if await call_of(context, new) is None:
        await context.tx.run(
            "update floor.waiter_calls set table_id = :new where table_id = :old and ended_at is null", old=old, new=new
        )
    context.changed("waiter")


# ---------- calls for a waiter
async def calls(context: Context, outlet: UUID) -> Sequence[Row[Any]]:
    """Oldest first."""
    return await context.tx.all(
        "select c.id, t.name as table_name, c.need, c.at from floor.waiter_calls c join floor.tables t on t.id = c.table_id"
        " where c.outlet_id = :outlet and c.ended_at is null order by c.at, c.id",
        outlet=outlet,
    )


async def call_of(context: Context, table: UUID) -> Row[Any] | None:
    return await context.tx.one(
        "select c.id, t.name as table_name, c.need, c.at from floor.waiter_calls c join floor.tables t on t.id = c.table_id"
        " where c.table_id = :table and c.ended_at is null",
        table=table,
    )


async def call(context: Context, table: UUID, need: str) -> None:
    """A table has one call at a time. A new one takes its place."""
    await context.tx.run(
        "insert into floor.waiter_calls (id, restaurant_id, outlet_id, table_id, need) values (:id, :restaurant, :outlet, :table, :need)"
        " on conflict (table_id) where ended_at is null do update set need = excluded.need, at = now()",
        id=uuid7(), restaurant=context.restaurant_id, outlet=context.outlet, table=table, need=need,
    )  # fmt: skip
    context.changed("waiter")


async def take_back_call(context: Context, table: UUID) -> None:
    await context.tx.run(
        "update floor.waiter_calls set ended_at = now() where table_id = :table and ended_at is null", table=table
    )
    context.changed("waiter")


async def finish_call(context: Context, call_id: UUID, at: datetime) -> None:
    """Someone went to the table. Pressed twice, the first one counts."""
    known = await context.tx.run(
        "update floor.waiter_calls set ended_at = coalesce(ended_at, :at), ended_by = coalesce(ended_by, :person)"
        " where id = :id and outlet_id = :outlet",
        id=call_id, at=at, person=context.person, outlet=context.outlet,
    )  # fmt: skip
    if not known:
        raise not_found("This call")
    context.changed("waiter")
