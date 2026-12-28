"""Things that already happened and that someone should look at. The owner sees them under "Needs you"."""

import json
from typing import Any, Literal
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context

type Kind = Literal[
    "changed-twice", "device-removed", "different-sum", "extra-payment", "late", "missing-bill", "not-allowed", "paid-twice",
    "refund-failed", "wrong-clock",
]  # fmt: skip


async def add(context: Context, kind: Kind, subject: UUID, amount: int = 0, **details: object) -> None:
    """Asks once about each subject. `details` never hold a customer's name or number."""
    if kind == "not-allowed":
        # Who did it, and where. The bill may belong to someone else.
        details |= {
            "person": str(context.person) if context.person else None,
            "device": str(context.device) if context.device else None,
        }
    await context.tx.run(
        "insert into core.checks (id, restaurant_id, outlet_id, kind, subject_id, amount, details)"
        " values (:id, :restaurant, :outlet, :kind, :subject, :amount, cast(:details as jsonb)) on conflict (kind, subject_id) do nothing",
        id=uuid7(), restaurant=context.restaurant_id, outlet=context.outlet, kind=kind, subject=subject, amount=amount,
        details=json.dumps(details),
    )  # fmt: skip


async def lock(context: Context, check: UUID) -> Row[Any] | None:
    return await context.tx.one("select * from core.checks where id = :id for update", id=check)


async def finish(context: Context, check: UUID, answer: str) -> None:
    await context.tx.run(
        "update core.checks set done_at = now(), done_by = :person, answer = :answer where id = :id",
        id=check, person=context.person, answer=answer,
    )  # fmt: skip
