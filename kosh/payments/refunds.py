"""Money that goes back. Each refund has one record, and its ID stops the payment company from paying twice."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID, uuid7

import structlog
from sqlalchemy import Row

from kosh.core import checks
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import job
from kosh.payments import Method, accounts, gateway

log = structlog.get_logger("kosh")


@dataclass(frozen=True)
class Back:
    """One part of the money of a credit note."""

    payment: UUID
    amount: int
    method: Method
    # By the payment company. Otherwise a person gives it: from the till, or in their own bank app.
    by_company: bool


async def start(context: Context, payment: UUID, reason: str, day: date, amount: int | None = None) -> str:
    """The whole payment goes back, or a part that no bill needed. The answer is the number that the guest reads, such as "RF-0001"."""
    row = await context.tx.one("select amount, method from payments.payments where id = :id", id=payment)
    if row is None:
        raise RuntimeError("There is no such payment")
    return await _add(context, Back(payment, amount or row.amount, row.method, by_company=True), reason, day)


async def left_of(context: Context, order: UUID) -> Sequence[Row[Any]]:
    """The payments of a bill that did not go back yet, oldest first: `id`, `method`, `provider`, `drawer_id` and `left`."""
    return await context.tx.all(
        "select * from (select p.id, p.method, p.provider, p.drawer_id, p.at, p.amount - p.extra - p.tip - coalesce((select sum(r.amount)"
        " from payments.refunds r where r.payment_id = p.id and r.credit_note_id is not null and r.state <> 'failed'), 0) as left"
        " from payments.payments p where p.order_id = :order) p where p.left > 0 order by p.at, p.id",
        order=order,
    )


async def tips_of(context: Context, order: UUID) -> Sequence[Row[Any]]:
    """The payments of a bill whose tip did not go back, as in `left_of`."""
    return await context.tx.all(
        "select p.id, p.method, p.provider, p.drawer_id, p.tip as left from payments.payments p where p.order_id = :order and p.tip > 0"
        " and not exists (select from payments.refunds r where r.payment_id = p.id and r.is_tip) order by p.at, p.id",
        order=order,
    )


async def give_tip_back(context: Context, back: Back, reason: str, day: date, drawer: UUID | None = None) -> None:
    await _add(context, back, reason, day, drawer=drawer, is_tip=True)


async def give_back(
    context: Context, credit_note: UUID, back: Back, reason: str, day: date, drawer: UUID | None = None
) -> None:
    """Money for a credit note. What a person gives back by hand is done at once."""
    await _add(context, back, reason, day, credit_note, drawer)


async def _add(
    context: Context,
    back: Back,
    reason: str,
    day: date,
    credit_note: UUID | None = None,
    drawer: UUID | None = None,
    *,
    is_tip: bool = False,
) -> str:
    outlet, refund = context.outlet_id, uuid7()
    await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 9))", id=str(outlet))
    serial = await context.tx.value(
        "insert into payments.refunds (id, restaurant_id, outlet_id, payment_id, serial, amount, reason, business_day, person_id,"
        " credit_note_id, method, provider, drawer_id, is_tip, state, done_at)"
        " select :id, :restaurant, :outlet, p.id, (select coalesce(max(serial), 0) + 1 from payments.refunds where outlet_id = :outlet),"
        " :amount, :reason, :day, :person, :note, :method, case when :by_company then p.provider else 'by-hand' end, :drawer, :is_tip,"
        " case when :by_company then 'waiting' else 'done' end, case when not :by_company then now() end"
        " from payments.payments p where p.id = :payment returning serial",
        id=refund, restaurant=context.restaurant_id, outlet=outlet, person=context.person, note=credit_note, drawer=drawer, is_tip=is_tip,
        reason=reason, day=day, **vars(back),
    )  # fmt: skip
    if back.by_company:
        await context.later("payments.refund", urgent=True, refund=str(refund))
    return number(serial)


def number(serial: int) -> str:
    return f"RF-{serial:04d}"


async def done_by_hand(context: Context, refund: UUID) -> None:
    """The payment company could not do it, and a person gave the money back another way."""
    await context.tx.run(
        "update payments.refunds set state = 'done', provider = 'by-hand', done_at = now() where id = :id and state <> 'done'",
        id=refund,
    )


async def of_credit_notes(context: Context, notes: Sequence[UUID]) -> Sequence[Row[Any]]:
    """How the money of these credit notes went back, and how far it is."""
    return await context.tx.all(
        "select credit_note_id, method, provider, state, amount from payments.refunds where credit_note_id = any(:ids) order by serial",
        ids=list(notes),
    )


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
            "select r.*, p.provider_payment_id, q.account_id from payments.refunds r join payments.payments p on p.id = r.payment_id"
            " left join payments.payment_requests q on q.id = p.request_id"
            " where r.id = :id and r.state in ('waiting', 'accepted') and r.provider <> 'by-hand' for update of r",
            id=refund,
        )
        if row is None:
            return
        context.outlet = row.outlet_id
        state, theirs, problem = row.state, row.provider_refund_id, ""
        try:
            state, theirs = await accounts.ask(
                context, row.provider, row.account_id,
                lambda account: gateway.refund(account, row.provider_payment_id, row.amount, refund, row.provider_refund_id),
            )  # fmt: skip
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
