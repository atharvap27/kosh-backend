"""Where ideas are kept: found by Kosh, then approved or dismissed by the owner."""

import json
from collections.abc import Sequence
from datetime import date
from typing import Any, Literal, NamedTuple
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found

type Found = Literal["pair", "buy-less", "extra-captain", "invite-back"]
# The first ones come with exact numbers from our own code. Gemini thinks of the others.
type Kind = Found | Literal["kitchen-note", "new-dish", "change-price", "change-dish", "post", "to-do"]
type Area = Literal["menu", "kitchen", "service", "prices", "sales", "stock", "staff", "guests"]
# A waiting idea is looked at afresh after a week. A dismissed one does not come back for three months.
FRESH_FOR = 7
REST = 90


class Idea(NamedTuple):
    kind: Kind
    # What it is about, such as a dish. The same idea is not found twice.
    subject: str
    # Numbers for the page of the idea, and for its result later.
    facts: dict[str, Any]
    title: str
    reason: str
    why: str
    # Paise a month, or once. None if nobody can know it before.
    worth: int | None
    area: Area = "sales"
    # The figure that shows later whether it worked.
    goal: dict[str, str] | None = None


async def every(context: Context) -> Sequence[Row[Any]]:
    """Of all outlets: the newest decision first, and the most money first among those that wait."""
    return await context.tx.all(
        "select i.*, o.name as outlet from ai.ideas i join restaurants.outlets o on o.id = i.outlet_id where i.state <> 'gone'"
        " order by i.decided_on desc nulls first, i.found_at::date desc, i.rank, i.worth desc nulls last, i.id"
    )


async def waiting(context: Context) -> int:
    many: int = await context.tx.value("select count(*) from ai.ideas where state = 'waiting'")
    return many


async def lock(context: Context, idea: UUID) -> Row[Any]:
    row = await context.tx.one(
        "select i.*, o.name as outlet from ai.ideas i join restaurants.outlets o on o.id = i.outlet_id"
        " where i.id = :id and i.state <> 'gone' for update of i",
        id=idea,
    )
    if row is None:
        raise not_found("This idea")
    return row


async def running(context: Context, kind: Kind, today: date) -> Sequence[Row[Any]]:
    """What the owner approved for this outlet, until its last day."""
    return await context.tx.all(
        "select * from ai.ideas where kind = :kind and state = 'approved' and cast(plan->>'until' as date) >= :today"
        " and (plan->>'outlet' is null or cast(plan->>'outlet' as uuid) = :outlet) order by worth desc nulls last",
        kind=kind, today=today, outlet=context.outlet_id,
    )  # fmt: skip


# ---------- finding
async def forget_old(context: Context, today: date) -> dict[tuple[str, str], str]:
    """Takes away what waited for a week. Returns the ideas that should not be found again now, with their state."""
    await context.tx.run(
        "update ai.ideas set state = 'gone' where outlet_id = :outlet and state = 'waiting' and found_at < now() - make_interval(days => :days)",
        outlet=context.outlet_id, days=FRESH_FOR,
    )  # fmt: skip
    rows = await context.tx.all(
        "select kind, subject, state from ai.ideas where outlet_id = :outlet and (state = 'waiting'"
        " or (state = 'approved' and cast(plan->>'until' as date) >= :today) or (state <> 'gone' and decided_on > cast(:today as date) - cast(:rest as integer)))",
        outlet=context.outlet_id, today=today, rest=REST,
    )  # fmt: skip
    return {(row.kind, row.subject): row.state for row in rows}


async def add(context: Context, ideas: Sequence[Idea]) -> None:
    await context.tx.run_each(
        "insert into ai.ideas (id, restaurant_id, outlet_id, kind, subject, facts, title, reason, why, worth, area, rank, goal)"
        " values (:id, :restaurant, :outlet, :kind, :subject, cast(:facts as jsonb), :title, :reason, :why, :worth, :area, :rank, cast(:goal as jsonb)) on conflict do nothing",
        [
            idea._asdict() | {
                "id": uuid7(), "restaurant": context.restaurant_id, "outlet": context.outlet_id, "facts": json.dumps(idea.facts, ensure_ascii=False),
                "rank": rank, "goal": json.dumps(idea.goal, ensure_ascii=False) if idea.goal else None,
            }
            for rank, idea in enumerate(ideas)
        ],
    )  # fmt: skip


async def looked(context: Context, day: date) -> None:
    await context.tx.run(
        "insert into ai.looks (outlet_id, restaurant_id, looked_on) values (:outlet, :restaurant, :day)"
        " on conflict (outlet_id) do update set looked_on = excluded.looked_on, started_at = null, problem = null",
        outlet=context.outlet_id, restaurant=context.restaurant_id, day=day,
    )  # fmt: skip


async def look_started(context: Context, day: date) -> bool:
    """False if Kosh is looking already."""
    return bool(
        await context.tx.run(
            "insert into ai.looks (outlet_id, restaurant_id, looked_on, started_at) values (:outlet, :restaurant, cast(:day as date) - 1, now())"
            " on conflict (outlet_id) do update set started_at = now(), problem = null"
            " where looks.started_at is null or looks.started_at < now() - interval '10 minutes'",
            outlet=context.outlet_id, restaurant=context.restaurant_id, day=day,
        )
    )  # fmt: skip


async def look_failed(context: Context, problem: str) -> None:
    await context.tx.run(
        "update ai.looks set started_at = null, problem = :problem where outlet_id = :outlet",
        problem=problem,
        outlet=context.outlet_id,
    )


async def last_look(context: Context) -> Row[Any] | None:
    """`looked_on`, `is_looking` and why the last one failed."""
    return await context.tx.one(
        "select looked_on, coalesce(started_at > now() - interval '10 minutes', false) as is_looking, problem from ai.looks where outlet_id = :outlet",
        outlet=context.outlet_id,
    )


async def of_outlet(context: Context) -> Sequence[Row[Any]]:
    """What Kosh suggested here and the owner has not forgotten, the newest first."""
    return await context.tx.all(
        "select * from ai.ideas where outlet_id = :outlet and state <> 'gone' order by found_at desc, rank limit 60",
        outlet=context.outlet_id,
    )


# ---------- deciding
async def approve(context: Context, idea: UUID, plan: dict[str, Any], made: dict[str, Any], day: date) -> None:
    await context.tx.run(
        "update ai.ideas set state = 'approved', plan = cast(:plan as jsonb), made = cast(:made as jsonb), because = null,"
        " decided_on = :day, decided_by = :person where id = :id",
        id=idea, plan=json.dumps(plan, ensure_ascii=False), made=json.dumps(made), day=day, person=context.person_id,
    )  # fmt: skip


async def dismiss(context: Context, idea: UUID, because: str, day: date) -> None:
    await context.tx.run(
        "update ai.ideas set state = 'dismissed', plan = null, made = null, because = :because, decided_on = :day, decided_by = :person"
        " where id = :id",
        id=idea, because=because, day=day, person=context.person_id,
    )  # fmt: skip


async def bring_back(context: Context, idea: Row[Any]) -> None:
    """It waits again, for another week."""
    await context.tx.run(
        "update ai.ideas set state = 'gone' where outlet_id = :outlet and kind = :kind and subject = :subject and id <> :id and state = 'waiting'",
        outlet=idea.outlet_id, kind=idea.kind, subject=idea.subject, id=idea.id,
    )  # fmt: skip
    await context.tx.run(
        "update ai.ideas set state = 'waiting', plan = null, made = null, because = null, decided_on = null, decided_by = null,"
        " found_at = now() where id = :id",
        id=idea.id,
    )
