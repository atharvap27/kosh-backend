"""What already happened and needs the owner's eyes, such as a guest who paid too much."""

from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Row

from kosh.core import audit, checks
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.counter import here
from kosh.payments import refunds

type Answer = Literal["give-back", "keep", "gave-back", "seen"]
# What the owner can say to each kind.
ANSWERS: dict[str, tuple[Answer, ...]] = {
    "extra-payment": ("give-back", "keep"),
    "refund-failed": ("gave-back", "seen"),
    "not-allowed": ("seen",),
    "paid-twice": ("seen",),
}


async def waiting(context: Context) -> Sequence[Row[Any]]:
    """Nobody has answered these yet, the oldest first, with the bill or order that each is about."""
    return await context.tx.all(
        "select c.id, c.kind, c.at, coalesce(c.amount, 0) as amount, o.id as sale, coalesce(n.short, case q.source when 'website' then 'K-' else 'QR-' end || q.serial, '') as bill,"
        " coalesce(b.place, '') as place, coalesce(w.name, '') as by, p.method as mode from core.checks c"
        " left join payments.refunds r on c.kind = 'refund-failed' and r.id = c.subject_id"
        " left join payments.payments p on p.id = case c.kind when 'refund-failed' then r.payment_id when 'not-allowed' then null else c.subject_id end"
        " left join orders.orders o on o.id = case c.kind when 'not-allowed' then c.subject_id else p.order_id end"
        " left join orders.order_requests q on q.id = p.order_request_id"
        " left join billing.bills b on b.order_id = o.id and b.state not in ('replaced', 'cancelled')"
        " left join billing.bill_numbers n on n.id = b.number_id left join identity.people w on w.id = o.closed_by"
        " where c.outlet_id = :outlet and c.done_at is null and c.kind = any(:kinds) order by c.at",
        outlet=context.outlet, kinds=list(ANSWERS),
    )  # fmt: skip


async def answer(context: Context, check: UUID, said: Answer) -> None:
    row = await checks.lock(context, check)
    if row is None or row.outlet_id != context.outlet:
        raise not_found("This question")
    if row.done_at:
        raise refused("Someone answered this already.")
    if said not in ANSWERS.get(row.kind, ()):
        raise refused("Choose one of the answers.")
    if said == "give-back":
        await refunds.start(context, row.subject_id, "Paid too much", (await here(context)).day, row.amount)
    if said == "gave-back":
        await refunds.done_by_hand(context, row.subject_id)
    await checks.finish(context, check, said)
    await audit.note(
        context, "check.answered", subject=row.subject_id, amount=row.amount, after={"kind": row.kind, "answer": said}
    )
    context.changed("office", "bills")
