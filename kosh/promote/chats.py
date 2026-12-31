"""What the owner and Kosh say about a post."""

import json
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found, too_many

A_DAY = 60


async def say(context: Context, chat: UUID, turn: UUID, said: str) -> None:
    """The app makes both IDs. A talk starts with its first line."""
    today = await context.tx.value("select count(*) from promote.chat_turns where said_at > now() - interval '1 day'")
    if today >= A_DAY:
        raise too_many("You and Kosh talked a lot about posts today. Go on tomorrow, or write the post yourself.")
    if await context.tx.value(
        "select 1 from promote.chat_turns where chat_id = :chat and (person_id <> :person or outlet_id <> :outlet) limit 1",
        chat=chat, person=context.person_id, outlet=context.outlet_id,
    ):  # fmt: skip
        raise not_found("This talk")
    await context.tx.run(
        "insert into promote.chat_turns (id, restaurant_id, outlet_id, chat_id, person_id, said)"
        " values (:id, :restaurant, :outlet, :chat, :person, :said)",
        id=turn, restaurant=context.restaurant_id, outlet=context.outlet_id, chat=chat, person=context.person_id, said=said,
    )  # fmt: skip


async def turn(context: Context, turn: UUID) -> Row[Any] | None:
    return await context.tx.one("select * from promote.chat_turns where id = :id", id=turn)


async def turns(context: Context, chat: UUID) -> Sequence[Row[Any]]:
    """The oldest first."""
    return await context.tx.all(
        "select * from promote.chat_turns where chat_id = :chat order by said_at, id",
        chat=chat,
    )


async def own_turns(context: Context, chat: UUID) -> Sequence[Row[Any]]:
    """Of this person, at this outlet."""
    return [
        row
        for row in await turns(context, chat)
        if row.person_id == context.person_id and row.outlet_id == context.outlet_id
    ]


async def answer(context: Context, turn: UUID, answer: dict[str, Any]) -> None:
    await context.tx.run(
        "update promote.chat_turns set state = 'answered', answer = cast(:answer as jsonb) where id = :id and state = 'waiting'",
        id=turn, answer=json.dumps(answer, ensure_ascii=False),
    )  # fmt: skip


async def fail(context: Context, turn: UUID, problem: str) -> None:
    await context.tx.run(
        "update promote.chat_turns set state = 'failed', problem = :problem where id = :id and state = 'waiting'",
        id=turn, problem=problem,
    )  # fmt: skip
