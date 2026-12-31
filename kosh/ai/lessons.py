"""What Kosh learned about a restaurant: which ideas worked, which did not, and what the owner told it."""

from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found

type Kind = Literal["worked", "no-change", "did-not-work", "dismissed", "owner"]
# More would only confuse. The oldest are left out.
MOST = 60


async def every(context: Context) -> Sequence[Row[Any]]:
    """Of this outlet, the newest first."""
    return await context.tx.all(
        "select id, idea_id, kind, lesson, learned_at from ai.lessons where outlet_id = :outlet and removed_at is null"
        " order by learned_at desc, id desc limit :most",
        outlet=context.outlet_id, most=MOST,
    )  # fmt: skip


async def learn(context: Context, kind: Kind, lesson: str, idea: UUID | None = None) -> None:
    """One for each idea. A later one takes its place, unless the owner said that it is not right."""
    await context.tx.run(
        "insert into ai.lessons (id, restaurant_id, outlet_id, idea_id, kind, lesson) values (:id, :restaurant, :outlet, :idea, :kind, :lesson)"
        " on conflict (idea_id) do update set kind = excluded.kind, lesson = excluded.lesson, learned_at = now()"
        " where lessons.removed_at is null and (lessons.kind, lessons.lesson) is distinct from (excluded.kind, excluded.lesson)",
        id=uuid7(), restaurant=context.restaurant_id, outlet=context.outlet_id, idea=idea, kind=kind, lesson=lesson[:600],
    )  # fmt: skip


async def remove(context: Context, lesson: UUID) -> None:
    changed = await context.tx.run(
        "update ai.lessons set removed_at = now() where id = :id and removed_at is null", id=lesson
    )
    if not changed:
        raise not_found("This")


async def forget_idea(context: Context, idea: UUID) -> None:
    """The owner changed their mind about a dismissed idea."""
    await context.tx.run(
        "update ai.lessons set removed_at = now() where idea_id = :idea and kind = 'dismissed'", idea=idea
    )
