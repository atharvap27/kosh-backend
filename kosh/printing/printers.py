"""The printers that an owner named. None is connected yet, so what each would print is saved as a PDF with its name."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Row

from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import not_found, refused


async def printers(context: Context, outlet: UUID) -> Sequence[Row[Any]]:
    """`station` is the name of the only station whose dishes it prints, or null for everything."""
    return await context.tx.all(
        "select p.id, p.name, p.connection, p.prints, s.name as station from printing.printers p"
        " left join kitchen.stations s on s.id = p.station_id"
        " where p.outlet_id = :outlet and p.archived_at is null order by p.created_at, p.id",
        outlet=outlet,
    )


async def add(
    context: Context, printer: UUID, outlet: UUID, *, name: str, connection: str, prints: str, station: str | None
) -> None:
    if name.lower() in {row.name.lower() for row in await printers(context, outlet)}:
        raise refused("You have a printer with this name.")
    station_id = await context.tx.value("select id from kitchen.stations where name = :name", name=station)
    if station and station_id is None:
        raise not_found("This part of the kitchen")
    await context.tx.run(
        "insert into printing.printers (id, restaurant_id, outlet_id, name, connection, prints, station_id)"
        " values (:id, :restaurant, :outlet, :name, :connection, :prints, :station)",
        id=printer, restaurant=context.restaurant_id, outlet=outlet, name=name, connection=connection, prints=prints,
        station=station_id,
    )  # fmt: skip
    await audit.note(context, "printer.added", subject=printer, after={"name": name})


async def remove(context: Context, printer: UUID, outlet: UUID) -> None:
    name = await context.tx.value(
        "update printing.printers set archived_at = now() where id = :id and outlet_id = :outlet and archived_at is null returning name",
        id=printer, outlet=outlet,
    )  # fmt: skip
    if name is None:
        raise not_found("This printer")
    await audit.note(context, "printer.removed", subject=printer, before={"name": name})
