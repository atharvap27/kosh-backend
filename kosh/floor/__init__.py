"""Areas and tables, and the secret code in the QR code of each table."""

from collections.abc import Sequence
from typing import Any, NamedTuple
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import not_found
from kosh.core.secrets import letter_code

CODE_LENGTH = 10
USUAL_SEATS = 4


class Area(NamedTuple):
    id: UUID
    name: str
    letter: str
    tables: int
    # Of table 1, 2 and so on. Tables that are not in it stay as they are.
    seats: tuple[int, ...] = ()


async def areas(context: Context, outlet: UUID) -> list[Area]:
    rows = await context.tx.all(
        "select a.id, a.name, a.letter, a.table_count, array(select t.seats from floor.tables t"
        " where t.area_id = a.id and t.number <= a.table_count order by t.number) as seats"
        " from floor.areas a where a.outlet_id = :outlet and a.archived_at is null order by a.position",
        outlet=outlet,
    )
    return [
        Area(
            row.id,
            row.name,
            row.letter,
            row.table_count,
            (*row.seats, *[USUAL_SEATS] * (row.table_count - len(row.seats))),
        )
        for row in rows
    ]


async def tables(context: Context, outlet: UUID) -> Sequence[Row[Any]]:
    return await context.tx.all(
        "select t.id, t.name, t.seats, a.name as area from floor.tables t join floor.areas a on a.id = t.area_id"
        " where t.outlet_id = :outlet and t.archived_at is null order by a.position, t.number",
        outlet=outlet,
    )


async def table(context: Context, outlet: UUID, name: str) -> UUID:
    found: UUID | None = await context.tx.value(
        "select id from floor.tables where outlet_id = :outlet and name = :name and archived_at is null",
        outlet=outlet,
        name=name,
    )
    if found is None:
        raise not_found("This table")
    return found


async def names(context: Context, tables: Sequence[UUID]) -> dict[UUID, str]:
    rows = await context.tx.all("select id, name from floor.tables where id = any(:ids)", ids=list(tables))
    return {row.id: row.name for row in rows}


async def save_areas(context: Context, outlet: UUID, wanted: Sequence[Area]) -> None:
    """Area letter T with 3 tables has T1, T2 and T3. A table keeps its QR code when its area gets another letter."""
    # Two people who save at once wait for each other.
    await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 2))", id=str(outlet))
    same = {"restaurant": context.restaurant_id, "outlet": outlet}
    await context.tx.run(
        "update floor.areas set archived_at = now() where outlet_id = :outlet and archived_at is null and id <> all(:ids)",
        outlet=outlet, ids=[area.id for area in wanted],
    )  # fmt: skip
    await context.tx.run_each(
        "insert into floor.areas (id, restaurant_id, outlet_id, name, letter, position, table_count)"
        " values (:id, :restaurant, :outlet, :name, :letter, :position, :tables) on conflict (id) do update set"
        " name = excluded.name, letter = excluded.letter, position = excluded.position, table_count = excluded.table_count,"
        " archived_at = null where areas.outlet_id = excluded.outlet_id",
        [{**area._asdict(), **same, "position": position} for position, area in enumerate(wanted)],
    )
    rows = await context.tx.all(
        "select id, area_id, number, name, archived_at from floor.tables where outlet_id = :outlet", outlet=outlet
    )
    known = {(row.area_id, row.number): row for row in rows}
    names = _table_names(wanted)
    as_it_was = {place for place, row in known.items() if row.archived_at is None and names.get(place) == row.name}
    # First free all names that change, so that two areas can swap letters.
    await context.tx.run_each(
        "update floor.tables set archived_at = now() where id = :id",
        [{"id": row.id} for place, row in known.items() if row.archived_at is None and place not in as_it_was],
    )
    changed = {place: name for place, name in names.items() if place not in as_it_was}
    await context.tx.run_each(
        "update floor.tables set name = :name, archived_at = null where id = :id",
        [{"id": known[place].id, "name": name} for place, name in changed.items() if place in known],
    )
    await context.tx.run_each(
        "insert into floor.tables (id, restaurant_id, outlet_id, area_id, number, name)"
        " values (:id, :restaurant, :outlet, :area, :number, :name)",
        [
            {"id": uuid7(), **same, "area": area, "number": number, "name": name}
            for (area, number), name in changed.items()
            if (area, number) not in known
        ],
    )
    await context.tx.run_each(
        "update floor.tables set seats = :seats where area_id = :area and number = :number and seats <> :seats",
        [
            {"area": area.id, "number": number, "seats": seats}
            for area in wanted
            for number, seats in enumerate(area.seats[: area.tables], 1)
        ],
    )


def _table_names(wanted: Sequence[Area]) -> dict[tuple[UUID, int], str]:
    """An area without a letter, or with one that is taken, has no tables yet. The owner is still typing."""
    names: dict[tuple[UUID, int], str] = {}
    taken = set()
    for area in wanted:
        if area.letter and area.letter not in taken:
            taken.add(area.letter)
            names |= {(area.id, number): f"{area.letter}{number}" for number in range(1, area.tables + 1)}
    return names


async def has_codes(context: Context, outlet: UUID) -> bool:
    return bool(
        await context.tx.value(
            "select 1 from floor.tables where outlet_id = :outlet and archived_at is null and code is not null limit 1",
            outlet=outlet,
        )
    )


async def table_codes(context: Context, outlet: UUID, *, make_new: bool) -> list[tuple[str, str]]:
    """Each table with its code. New codes stop the ones that were printed before."""
    rows = await context.tx.all(
        "select t.id, t.name, t.code from floor.tables t join floor.areas a on a.id = t.area_id"
        " where t.outlet_id = :outlet and t.archived_at is null order by a.position, t.number for update of t",
        outlet=outlet,
    )
    codes = {row.id: letter_code(CODE_LENGTH) if make_new or not row.code else row.code for row in rows}
    await context.tx.run_each(
        "update floor.tables set code = :code where id = :id",
        [{"id": row.id, "code": codes[row.id]} for row in rows if row.code != codes[row.id]],
    )
    if make_new:
        # Phones that scanned an old code have to scan the new one.
        await context.tx.run(
            "update floor.table_visits set ends_at = now() where outlet_id = :outlet and ends_at > now()", outlet=outlet
        )
        await audit.note(context, "tables.new_codes", after={"tables": len(rows)})
    return [(row.name, codes[row.id]) for row in rows]
