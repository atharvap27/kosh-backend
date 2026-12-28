"""Offers that Kosh suggests for a post, and the words that Gemini writes for one."""

import json
from collections.abc import Sequence
from datetime import date
from typing import Any, NamedTuple
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found, too_many

# A refused offer does not come back for three months.
REST = 90
WORDINGS_A_DAY = 60


class Offer(NamedTuple):
    kind: str
    # What it is about, such as a weekday or a dish.
    subject: str
    offer: str
    title: str
    reason: str
    expected: str
    worth: int
    # A festival is over after its day.
    until: date | None = None


async def open_now(context: Context, today: date) -> Sequence[Row[Any]]:
    return await context.tx.all(
        "select * from promote.offers where outlet_id = :outlet and state = 'open' and (until is null or until >= :today)"
        " order by until nulls last, worth desc, id",
        outlet=context.outlet_id, today=today,
    )  # fmt: skip


async def refused(context: Context) -> set[tuple[str, str]]:
    await context.tx.run(
        "delete from promote.offers where outlet_id = :outlet and state = 'refused' and found_at < now() - make_interval(days => :days)",
        outlet=context.outlet_id, days=REST,
    )  # fmt: skip
    rows = await context.tx.all(
        "select kind, subject from promote.offers where outlet_id = :outlet and state = 'refused'",
        outlet=context.outlet_id,
    )
    return {(row.kind, row.subject) for row in rows}


async def replace_open(context: Context, offers: Sequence[Offer]) -> None:
    """The newest ones. An offer that is still good keeps its ID, because someone may be looking at it."""
    await context.tx.run(
        "delete from promote.offers where outlet_id = :outlet and state = 'open' and not (kind || '/' || subject) = any(:good)",
        outlet=context.outlet_id, good=[f"{offer.kind}/{offer.subject}" for offer in offers],
    )  # fmt: skip
    await context.tx.run_each(
        "insert into promote.offers (id, restaurant_id, outlet_id, kind, subject, offer, title, reason, expected, worth, until)"
        " values (:id, :restaurant, :outlet, :kind, :subject, :offer, :title, :reason, :expected, :worth, :until)"
        " on conflict (outlet_id, kind, subject) do update set offer = excluded.offer, title = excluded.title, reason = excluded.reason,"
        " expected = excluded.expected, worth = excluded.worth, until = excluded.until, found_at = now() where offers.state = 'open'",
        [offer._asdict() | {"id": uuid7(), "restaurant": context.restaurant_id, "outlet": context.outlet_id} for offer in offers],
    )  # fmt: skip


async def refuse(context: Context, offer: UUID) -> None:
    if not await context.tx.run(
        "update promote.offers set state = 'refused', found_at = now() where id = :id and outlet_id = :outlet",
        id=offer, outlet=context.outlet_id,
    ):  # fmt: skip
        raise not_found("This offer")


async def restore(context: Context, offer: UUID | None) -> None:
    """One, or all of them."""
    await context.tx.run(
        "update promote.offers set state = 'open' where outlet_id = :outlet and state = 'refused'"
        " and (cast(:id as uuid) is null or id = :id)",
        id=offer, outlet=context.outlet_id,
    )  # fmt: skip


# ---------- words
async def ask_for_words(context: Context, wording: UUID, offer: str) -> None:
    asked = await context.tx.value("select count(*) from promote.wordings where asked_at > now() - interval '1 day'")
    if asked >= WORDINGS_A_DAY:
        raise too_many("Kosh wrote a lot of posts today. Write this one yourself, or come back tomorrow.")
    await context.tx.run(
        "insert into promote.wordings (id, restaurant_id, outlet_id, offer) values (:id, :restaurant, :outlet, :offer)",
        id=wording, restaurant=context.restaurant_id, outlet=context.outlet_id, offer=offer,
    )  # fmt: skip


async def wording(context: Context, wording: UUID) -> Row[Any]:
    row = await context.tx.one("select * from promote.wordings where id = :id", id=wording)
    if row is None:
        raise not_found("These words")
    return row


async def finish_words(context: Context, wording: UUID, words: dict[str, str] | None) -> None:
    """None if Gemini could not write them."""
    await context.tx.run(
        "update promote.wordings set state = :state, words = cast(:words as jsonb) where id = :id and state = 'waiting'",
        id=wording, state="written" if words else "failed", words=json.dumps(words, ensure_ascii=False) if words else None,
    )  # fmt: skip
