"""What Kosh tells the owner on the dashboard. Written once a day, or when the owner asks for a new look."""

import json
from collections.abc import Sequence
from datetime import date
from typing import Any

from sqlalchemy import Row

from kosh.core.context import Context


async def save(context: Context, day: date, insights: Sequence[dict[str, object]]) -> None:
    await context.tx.run(
        "insert into ai.briefings (outlet_id, restaurant_id, day, insights) values (:outlet, :restaurant, :day, cast(:insights as jsonb))"
        " on conflict (outlet_id, day) do update set insights = excluded.insights, written_at = now()",
        outlet=context.outlet_id, restaurant=context.restaurant_id, day=day, insights=json.dumps(insights, ensure_ascii=False),
    )  # fmt: skip


async def newest(context: Context, since: date) -> Row[Any] | None:
    """`day`, `insights` and `written_at`. None if the last one is older."""
    return await context.tx.one(
        "select day, insights, written_at from ai.briefings where outlet_id = :outlet and day >= :since order by day desc limit 1",
        outlet=context.outlet_id, since=since,
    )  # fmt: skip
