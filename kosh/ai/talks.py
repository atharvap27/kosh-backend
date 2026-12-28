"""What was asked, answered and decided: conversations, their turns, and the changes that answers prepared."""

import json
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found, too_many

ASKED_AT_ONCE = 30
MINUTES = 10
A_DAY = 200
MOST_CONVERSATIONS = 30


async def add_turn(context: Context, conversation: UUID, turn: UUID, question: str) -> None:
    """The app makes both IDs. A conversation that is not there yet starts with this question."""
    asked = await context.tx.one(
        "select count(*) filter (where asked_at > now() - make_interval(mins => :minutes)) as lately, count(*) as today"
        " from ai.turns where asked_at > now() - interval '1 day'",
        minutes=MINUTES,
    )
    if asked and asked.lately >= ASKED_AT_ONCE:
        raise too_many(f"That was a lot of questions. Wait {MINUTES} minutes, then ask again.")
    if asked and asked.today >= A_DAY:
        raise too_many(f"You asked {A_DAY} questions in a day. Ask again tomorrow.")
    await context.tx.run(
        "insert into ai.conversations (id, restaurant_id, person_id) values (:id, :restaurant, :person) on conflict (id) do nothing",
        id=conversation, restaurant=context.restaurant_id, person=context.person_id,
    )  # fmt: skip
    if not await context.tx.value(
        "select 1 from ai.conversations where id = :id and person_id = :person",
        id=conversation,
        person=context.person_id,
    ):
        raise not_found("This conversation")
    await context.tx.run(
        "insert into ai.turns (id, restaurant_id, conversation_id, outlet_id, question) values (:id, :restaurant, :conversation, :outlet, :question)",
        id=turn, restaurant=context.restaurant_id, conversation=conversation, outlet=context.outlet_id, question=question,
    )  # fmt: skip


async def turn(context: Context, turn: UUID) -> Row[Any] | None:
    return await context.tx.one(
        "select t.*, c.person_id from ai.turns t join ai.conversations c on c.id = t.conversation_id where t.id = :id",
        id=turn,
    )


async def turns_before(context: Context, turn: Row[Any], most: int) -> Sequence[Row[Any]]:
    """The last answered ones of the same conversation, the oldest first."""
    rows = await context.tx.all(
        "select question, looked_up from ai.turns where conversation_id = :conversation and state = 'answered' and asked_at < :at"
        " order by asked_at desc limit :most",
        conversation=turn.conversation_id, at=turn.asked_at, most=most,
    )  # fmt: skip
    return rows[::-1]


async def answer(context: Context, turn: UUID, looked_up: dict[str, Any], answer: dict[str, Any]) -> bool:
    """False if it has an answer already."""
    changed = await context.tx.run(
        "update ai.turns set state = 'answered', looked_up = cast(:looked_up as jsonb), answer = cast(:answer as jsonb) where id = :id and state = 'waiting'",
        id=turn, looked_up=json.dumps(looked_up), answer=json.dumps(answer, ensure_ascii=False),
    )  # fmt: skip
    return changed == 1


async def fail(context: Context, turn: UUID, problem: str) -> None:
    await context.tx.run(
        "update ai.turns set state = 'failed', problem = :problem where id = :id and state = 'waiting'",
        id=turn, problem=problem,
    )  # fmt: skip


async def conversations(context: Context) -> Sequence[Row[Any]]:
    """Answered turns of this person's newest conversations, with what became of the prepared changes."""
    return await context.tx.all(
        "select t.*, a.kind, a.change, a.state as decided, a.outcome from ("
        "   select c.id, max(t.asked_at) as last from ai.conversations c join ai.turns t on t.conversation_id = c.id"
        "   where c.person_id = :person and t.state = 'answered' group by 1 order by 2 desc limit :most) c"
        " join ai.turns t on t.conversation_id = c.id left join ai.actions a on a.id = t.id"
        " where t.state = 'answered' order by c.last desc, t.asked_at",
        person=context.person_id, most=MOST_CONVERSATIONS,
    )  # fmt: skip


# ---------- prepared changes
async def add_action(context: Context, turn: UUID, kind: str, change: dict[str, Any]) -> None:
    await context.tx.run(
        "insert into ai.actions (id, restaurant_id, kind, change) values (:id, :restaurant, :kind, cast(:change as jsonb))",
        id=turn, restaurant=context.restaurant_id, kind=kind, change=json.dumps(change, ensure_ascii=False),
    )  # fmt: skip


async def lock_action(context: Context, turn: UUID) -> Row[Any] | None:
    return await context.tx.one("select * from ai.actions where id = :id for update", id=turn)


async def change_action(context: Context, turn: UUID, change: str) -> None:
    await context.tx.run("update ai.actions set change = cast(:change as jsonb) where id = :id", id=turn, change=change)


async def decide_action(context: Context, turn: UUID, state: str, outcome: str, before: str) -> None:
    await context.tx.run(
        "update ai.actions set state = :state, outcome = :outcome, before = cast(:before as jsonb), decided_by = :person, decided_at = now()"
        " where id = :id",
        id=turn, state=state, outcome=outcome, before=before, person=context.person_id,
    )  # fmt: skip


async def reopen_action(context: Context, turn: UUID) -> None:
    await context.tx.run(
        "update ai.actions set state = 'prepared', outcome = null, before = null, decided_by = null, decided_at = null where id = :id",
        id=turn,
    )
