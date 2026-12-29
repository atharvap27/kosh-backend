"""Keeps what Gemini wrote about the last ratings of an outlet, together with the facts it is about."""

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import NamedTuple

from kosh.core.context import Context


class Written(NamedTuple):
    summary: str
    steps: list[dict[str, str]]


def _hash(facts: Mapping[str, object]) -> bytes:
    return hashlib.sha256(json.dumps(facts, ensure_ascii=False, sort_keys=True).encode()).digest()


async def words(context: Context, facts: Mapping[str, object]) -> Written | None:
    """None if there are none yet, or if a guest rated since."""
    row = await context.tx.one(
        "select summary, steps from ai.advice where outlet_id = :outlet and facts_hash = :hash",
        outlet=context.outlet_id, hash=_hash(facts),
    )  # fmt: skip
    return Written(row.summary, row.steps) if row else None


async def save(context: Context, facts: Mapping[str, object], summary: str, steps: Sequence[dict[str, str]]) -> None:
    await context.tx.run(
        "insert into ai.advice (outlet_id, restaurant_id, facts_hash, summary, steps)"
        " values (:outlet, :restaurant, :hash, :summary, cast(:steps as jsonb)) on conflict (outlet_id) do update"
        " set facts_hash = excluded.facts_hash, summary = excluded.summary, steps = excluded.steps, written_at = now()",
        outlet=context.outlet_id, restaurant=context.restaurant_id, hash=_hash(facts), summary=summary,
        steps=json.dumps(steps, ensure_ascii=False),
    )  # fmt: skip
