"""Everything that was printed. There is no printer yet, so the till saves each print as a PDF."""

from typing import Any, Literal
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found

type Kind = Literal["bill", "kot", "z-report"]
type Printer = Literal["counter", "kitchen"]


async def add_job(
    context: Context, kind: Kind, subject: UUID, printer: Printer, *, is_duplicate: bool, job: UUID | None = None
) -> UUID:
    job = job or uuid7()
    await context.tx.run(
        "insert into printing.print_jobs (id, restaurant_id, outlet_id, kind, subject_id, printer, is_duplicate, person_id, device_id)"
        " values (:id, :restaurant, :outlet, :kind, :subject, :printer, :duplicate, :person, :device)",
        id=job, restaurant=context.restaurant_id, outlet=context.outlet, kind=kind, subject=subject, printer=printer,
        duplicate=is_duplicate, person=context.person, device=context.device,
    )  # fmt: skip
    return job


async def job_of(context: Context, job: UUID) -> Row[Any]:
    row = await context.tx.one(
        "select kind, subject_id, printer, is_duplicate from printing.print_jobs where id = :id and outlet_id = :outlet",
        id=job, outlet=context.outlet,
    )  # fmt: skip
    if row is None:
        raise not_found("This print")
    return row
