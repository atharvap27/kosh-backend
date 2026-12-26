"""Every change has an ID from the app. Sent twice, it happens once and gets the same answer."""

import json
from typing import Any, NamedTuple
from uuid import UUID

from kosh.core.context import Context
from kosh.core.problems import refused
from kosh.core.secrets import is_same


class Answer(NamedTuple):
    content: Any


async def answered_before(context: Context, command: UUID, request: bytes, number: int | None) -> Answer | None:
    """The saved answer, or None if this is new. Waits if the same command is running right now. `number` is the device's own count."""
    is_new = await context.tx.run(
        "insert into core.commands (restaurant_id, id, request, device_id, number) values (:restaurant, :id, :request, :device, :number)"
        " on conflict do nothing",
        restaurant=context.restaurant_id, id=command, request=request, device=context.device, number=number,
    )  # fmt: skip
    if is_new:
        return None
    row = await context.tx.one(
        "select request, answer from core.commands where restaurant_id = :restaurant and id = :id",
        restaurant=context.restaurant_id, id=command,
    )  # fmt: skip
    if row is None or not is_same(bytes(row.request), request):
        raise refused("This was already used for something else. Try again.")
    return Answer(row.answer)


async def save_answer(context: Context, command: UUID, answer: Any) -> None:
    await context.tx.run(
        "update core.commands set answer = cast(:answer as jsonb) where restaurant_id = :restaurant and id = :id",
        restaurant=context.restaurant_id, id=command, answer=json.dumps(answer),
    )  # fmt: skip
