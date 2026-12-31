"""The photos that Kosh makes, and how many of them are left this month."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found, refused, too_many
from kosh.settings import get_settings

THIS_MONTH = "date_trunc('month', now() at time zone 'Asia/Kolkata') at time zone 'Asia/Kolkata'"
# If the server stopped in the middle, nobody waits for this photo any longer.
LOST = "state = 'waiting' and asked_at < now() - interval '15 minutes'"


async def left(context: Context) -> int:
    """Photos that did not work do not count."""
    made = await context.tx.value(
        f"select count(*) from ai.pictures where asked_at >= {THIS_MONTH} and state <> 'failed'"  # noqa: S608
    )
    return max(0, get_settings().pictures_a_month - int(made))


async def _forget_lost(context: Context) -> None:
    await context.tx.run(
        f"update ai.pictures set state = 'failed', ended_at = now(), problem = 'This took too long. Try again.' where {LOST}"  # noqa: S608
    )


async def _check_left(context: Context, wanted: int) -> None:
    await _forget_lost(context)
    if wanted > (still := await left(context)):
        many = "no photos" if still == 0 else "1 photo" if still == 1 else f"{still} photos"
        raise too_many(f"Kosh can make {many} more for you this month. It starts again on the 1st.")


async def ask_for_dishes(context: Context, dishes: Sequence[UUID]) -> list[UUID]:
    """A dish that waits for a photo already, or for the owner's yes, is left out."""
    await _forget_lost(context)
    busy = {row.dish_id for row in await open_ones(context) if row.state in ("waiting", "ready")}
    wanted = [dish for dish in dict.fromkeys(dishes) if dish not in busy]
    await _check_left(context, len(wanted))
    made = {uuid7(): dish for dish in wanted}
    await context.tx.run_each(
        "insert into ai.pictures (id, restaurant_id, dish_id, person_id) values (:id, :restaurant, :dish, :person)",
        [
            {"id": id, "restaurant": context.restaurant_id, "dish": dish, "person": context.person_id}
            for id, dish in made.items()
        ],
    )
    return list(made)


async def ask_for_poster(context: Context, picture: UUID, shows: str) -> None:
    await _check_left(context, 1)
    await context.tx.run(
        "insert into ai.pictures (id, restaurant_id, shows, person_id) values (:id, :restaurant, :shows, :person)",
        id=picture, restaurant=context.restaurant_id, shows=shows, person=context.person_id,
    )  # fmt: skip


async def open_ones(context: Context) -> Sequence[Row[Any]]:
    """Of dishes: what is being made, what waits for a yes, and what did not work today."""
    return await context.tx.all(
        "select distinct on (dish_id) id, dish_id, state, file_id, problem from ai.pictures"
        " where dish_id is not null and (state in ('waiting', 'ready') or asked_at > now() - interval '1 day')"
        " order by dish_id, asked_at desc, id desc"
    )


async def one(context: Context, picture: UUID) -> Row[Any]:
    found = await context.tx.one("select * from ai.pictures where id = :id", id=picture)
    if found is None:
        raise not_found("This photo")
    return found


async def without_words(context: Context, pictures: Sequence[UUID]) -> Sequence[Row[Any]]:
    return await context.tx.all(
        "select id, dish_id from ai.pictures where id = any(:ids) and state = 'waiting' and shows = '' order by id",
        ids=list(pictures),
    )


async def describe(context: Context, words: dict[UUID, str]) -> None:
    await context.tx.run_each(
        "update ai.pictures set shows = :shows where id = :id",
        [{"id": id, "shows": shows[:900]} for id, shows in words.items()],
    )


async def ready(context: Context, picture: UUID, file: UUID) -> None:
    await context.tx.run(
        "update ai.pictures set state = 'ready', file_id = :file, ended_at = now() where id = :id",
        id=picture, file=file,
    )  # fmt: skip


async def failed(context: Context, picture: UUID, problem: str) -> None:
    await context.tx.run(
        "update ai.pictures set state = 'failed', problem = :problem, ended_at = now() where id = :id and state = 'waiting'",
        id=picture, problem=problem,
    )  # fmt: skip


async def decide(context: Context, picture: UUID, *, is_used: bool) -> tuple[UUID, UUID]:
    """Returns the dish and the file."""
    row = await one(context, picture)
    if row.dish_id is None or row.state != "ready":
        raise refused("This photo was decided about already.")
    await context.tx.run(
        "update ai.pictures set state = :state, file_id = null where id = :id",
        id=picture, state="used" if is_used else "refused",
    )  # fmt: skip
    return row.dish_id, row.file_id
