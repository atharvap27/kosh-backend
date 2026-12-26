"""Money that goes back. Each refund has one record, and its ID stops the payment company from paying twice."""

from datetime import date
from uuid import UUID, uuid7

import structlog

from kosh.core import checks
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import job
from kosh.payments import gateway

log = structlog.get_logger("kosh")


async def start(context: Context, payment: UUID, reason: str, day: date) -> str:
    """The whole payment goes back. The answer is the number that the guest reads, such as "RF-0001"."""
    row = await context.tx.one("select outlet_id, amount from payments.payments where id = :id", id=payment)
    if row is None:
        raise RuntimeError("There is no such payment")
    await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 9))", id=str(row.outlet_id))
    refund = uuid7()
    serial = await context.tx.value(
        "insert into payments.refunds (id, restaurant_id, outlet_id, payment_id, serial, amount, reason, business_day, person_id)"
        " values (:id, :restaurant, :outlet, :payment,"
        " (select coalesce(max(serial), 0) + 1 from payments.refunds where outlet_id = :outlet), :amount, :reason, :day, :person)"
        " returning serial",
        id=refund, restaurant=context.restaurant_id, outlet=row.outlet_id, payment=payment, amount=row.amount, reason=reason,
        day=day, person=context.person,
    )  # fmt: skip
    await context.later("payments.refund", urgent=True, refund=str(refund))
    return number(serial)


def number(serial: int) -> str:
    return f"RF-{serial:04d}"


async def numbers_of(context: Context, requests: list[UUID]) -> dict[UUID, str]:
    """The refund of each refused order that was paid."""
    rows = await context.tx.all(
        "select p.order_request_id, max(r.serial) as serial from payments.refunds r join payments.payments p on p.id = r.payment_id"
        " where p.order_request_id = any(:ids) group by 1",
        ids=requests,
    )
    return {row.order_request_id: number(row.serial) for row in rows}


@job("payments.refund")
async def send(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    """Asks for the money to go back, or how far it is. Asked again, the payment company does it only once."""
    refund = UUID(details["refund"])
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant)
        row = await tx.one(
            "select r.*, p.provider_payment_id from payments.refunds r join payments.payments p on p.id = r.payment_id"
            " where r.id = :id and r.state in ('waiting', 'accepted') for update of r",
            id=refund,
        )
        if row is None:
            return
        context.outlet = row.outlet_id
        state, theirs, problem = row.state, row.provider_refund_id, ""
        try:
            state, theirs = await gateway.refund(row.provider_payment_id, row.amount, refund, row.provider_refund_id)
        except gateway.RefusedByCompany as error:
            problem = str(error)
        except gateway.NotReachable:
            problem = "not reachable"
        await tx.run(
            "update payments.refunds set state = :state, provider_refund_id = :theirs, problem = :problem,"
            " asked_provider_at = now(), done_at = case when :is_done then now() end where id = :id",
            state=state, theirs=theirs, problem=problem, is_done=state == "done", id=refund,
        )  # fmt: skip
        if state == "failed" or (problem and problem != "not reachable"):
            # Someone has to look. Kosh goes on trying as long as it was only refused for now.
            log.error("refund does not go through", refund=str(refund), problem=problem)
            await checks.add(context, "refund-failed", refund, row.amount)
    await context.after_saving()


async def look_at_open(database: Database) -> None:
    """For the clock."""
    async with database.transaction() as tx:
        rows = await tx.all("select * from payments.open_refunds()")
    for row in rows:
        await send(database, row.restaurant_id, {"refund": str(row.id)})
