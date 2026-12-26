"""Things that already happened and that someone should look at. The owner sees them under "Needs you"."""

from typing import Literal
from uuid import UUID, uuid7

from kosh.core.context import Context

type Kind = Literal["extra-payment", "not-allowed", "paid-twice", "refund-failed"]


async def add(context: Context, kind: Kind, subject: UUID, amount: int) -> None:
    await context.tx.run(
        "insert into core.checks (id, restaurant_id, outlet_id, kind, subject_id, amount)"
        " values (:id, :restaurant, :outlet, :kind, :subject, :amount) on conflict (kind, subject_id) do nothing",
        id=uuid7(), restaurant=context.restaurant_id, outlet=context.outlet, kind=kind, subject=subject, amount=amount,
    )  # fmt: skip
