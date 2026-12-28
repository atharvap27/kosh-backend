"""What already happened and needs the owner's eyes, such as a guest who paid too much."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Row

from kosh.core import audit, checks
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.counter import here, lost
from kosh.payments import refunds

type Answer = Literal["give-back", "keep", "gave-back", "seen", "was-printed", "never-printed", "look-again"]
SEEN: tuple[Answer, ...] = ("seen",)
# What the owner can say to each kind.
ANSWERS: dict[str, tuple[Answer, ...]] = {
    "extra-payment": ("give-back", "keep"),
    "refund-failed": ("gave-back", "seen"),
    "missing-bill": ("was-printed", "never-printed", "look-again"),
    "changed-twice": SEEN,
    "device-removed": SEEN,
    "different-sum": SEEN,
    "late": SEEN,
    "not-allowed": SEEN,
    "paid-twice": SEEN,
    "wrong-clock": SEEN,
}


@dataclass(frozen=True)
class PaperBill:
    """What the owner reads on the paper of a bill that never came."""

    total: int
    day: date
    gst_rate: int


async def waiting(context: Context) -> Sequence[Row[Any]]:
    """Nobody has answered these yet, the oldest first, with the bill or order that each is about."""
    return await context.tx.all(
        "select c.id, c.kind, c.at, coalesce(c.amount, 0) as amount, o.id as sale, p.method as mode, c.details, coalesce(d.name, '') as till,"
        " coalesce(b.place, '') as place, coalesce(w.name, '') as by,"
        " coalesce(n.short, case q.source when 'website' then 'K-' else 'QR-' end || q.serial, c.details ->> 'bill', '') as bill"
        " from core.checks c"
        " left join payments.refunds r on r.id = c.subject_id"
        " left join payments.payments p on p.id = coalesce(r.payment_id, c.subject_id)"
        " left join billing.bills about on about.id = c.subject_id"
        " left join orders.orders o on o.id = coalesce(p.order_id, about.order_id, c.subject_id)"
        " left join orders.order_requests q on q.id = p.order_request_id"
        " left join lateral (select n.* from billing.bill_numbers n where n.order_id = o.id order by n.state = 'cancelled', n.given_at desc limit 1) n on true"
        " left join billing.bills b on b.number_id = n.id"
        " left join identity.devices d on d.id::text = coalesce(c.details ->> 'device', o.device_id::text)"
        " left join identity.people w on w.id::text = coalesce(c.details ->> 'person', o.closed_by::text, o.opened_by::text)"
        " where c.outlet_id = :outlet and c.done_at is null and c.kind = any(:kinds) order by c.at",
        outlet=context.outlet, kinds=list(ANSWERS),
    )  # fmt: skip


async def of_sale(context: Context, order: UUID) -> Sequence[Row[Any]]:
    """The notes on one bill, answered or not."""
    return await context.tx.all(
        "select c.kind, c.at, coalesce(c.amount, 0) as amount, c.details from core.checks c where c.subject_id = :order"
        " or c.subject_id in (select id from billing.bills where order_id = :order)"
        " or c.subject_id in (select id from payments.payments where order_id = :order) order by c.at",
        order=order,
    )


async def answer(context: Context, check: UUID, said: Answer, paper: PaperBill | None = None) -> None:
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
    if row.kind == "missing-bill":
        await _answer_missing(context, row, said, paper)
    await checks.finish(context, check, said)
    await audit.note(
        context, "check.answered", subject=row.subject_id, amount=paper.total if paper else row.amount,
        after={"kind": row.kind, "answer": said, "bill": row.details.get("bill")},
    )  # fmt: skip
    context.changed("office", "bills")


async def _answer_missing(context: Context, row: Row[Any], said: Answer, paper: PaperBill | None) -> None:
    if await lost.is_there(context, row):
        # It came while the owner was thinking about it.
        return
    if said == "look-again":
        raise refused("This bill is still not there. Switch the till on and connect it to the internet.")
    if said == "never-printed":
        await lost.never_printed(context, row)
    elif paper:
        await lost.was_printed(context, row, paper.total, paper.day, paper.gst_rate)
    else:
        raise refused("Type the total on the paper.")
