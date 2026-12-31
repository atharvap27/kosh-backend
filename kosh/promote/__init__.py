"""Posts for guests: a poster and its words. A post is a draft until the owner sends it or picks a time."""

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any, NamedTuple
from uuid import UUID

from sqlalchemy import Row

from kosh.core import files
from kosh.core.context import Context
from kosh.core.problems import not_found, refused


class Draft(NamedTuple):
    offer: str
    language: str
    caption: str
    caption_hindi: str
    poster: dict[str, Any]
    photo: UUID | None
    channels: Sequence[str]
    # A group of customers, or everyone who agreed.
    audience: str | None


async def every_post(context: Context) -> Sequence[Row[Any]]:
    """Of this outlet: drafts first, then what goes out last."""
    return await context.tx.all(
        "select * from promote.posts where outlet_id = :outlet"
        " order by state = 'draft' desc, coalesce(went_at, goes_at, created_at) desc, id desc",
        outlet=context.outlet_id,
    )


async def scheduled(context: Context, outlet: UUID) -> int:
    many: int = await context.tx.value(
        "select count(*) from promote.posts where outlet_id = :outlet and state = 'scheduled'", outlet=outlet
    )
    return many


async def lock(context: Context, post: UUID) -> Row[Any] | None:
    return await context.tx.one("select * from promote.posts where id = :id for update", id=post)


async def _own(context: Context, post: UUID) -> Row[Any]:
    row = await lock(context, post)
    if row is None or row.outlet_id != context.outlet_id:
        raise not_found("This post")
    return row


async def to_change(context: Context, post: UUID) -> Row[Any]:
    row = await _own(context, post)
    if row.state not in ("draft", "scheduled"):
        raise refused("This post went out already. Post it again to change it.")
    return row


async def save(context: Context, post: UUID, draft: Draft) -> None:
    """Writes a new draft, or changes one that nobody has seen."""
    values = draft._asdict() | {"poster": json.dumps(draft.poster), "channels": list(draft.channels)}
    if draft.photo and not await context.tx.value(
        "select 1 from core.files where id = :id and kind = 'poster-photo'", id=draft.photo
    ):
        raise not_found("This photo")
    added = await context.tx.run(
        "insert into promote.posts (id, restaurant_id, outlet_id, offer, language, caption, caption_hindi, poster, photo_id, channels, audience, person_id)"
        " values (:id, :restaurant, :outlet, :offer, :language, :caption, :caption_hindi, cast(:poster as jsonb), :photo, :channels, :audience, :person)"
        " on conflict do nothing",
        id=post, restaurant=context.restaurant_id, outlet=context.outlet_id, person=context.person, **values,
    )  # fmt: skip
    if added:
        return
    old = await to_change(context, post)
    await context.tx.run(
        "update promote.posts set offer = :offer, language = :language, caption = :caption, caption_hindi = :caption_hindi,"
        " poster = cast(:poster as jsonb), photo_id = :photo, channels = :channels, audience = :audience where id = :id",
        id=post, **values,
    )  # fmt: skip
    if old.photo_id != draft.photo:
        await _drop_photo(context, old.photo_id)


async def _drop_photo(context: Context, photo: UUID | None) -> None:
    """A post that was posted again shares its photo with the new one."""
    if photo and not await context.tx.value("select 1 from promote.posts where photo_id = :id limit 1", id=photo):
        await files.remove(context, photo)


async def _drop_picture(context: Context, picture: UUID | None) -> None:
    """The finished poster belongs to one post only."""
    if picture:
        await files.remove(context, picture)


async def delete(context: Context, post: UUID) -> None:
    if (await _own(context, post)).state != "draft":
        raise refused("Take the post back first. Then you can delete it.")
    [gone] = await context.tx.all("delete from promote.posts where id = :id returning photo_id, picture_id", id=post)
    await _drop_photo(context, gone.photo_id)
    await _drop_picture(context, gone.picture_id)


async def goes_out(
    context: Context, post: UUID, channels: Sequence[str], at: datetime | None, picture: UUID | None
) -> None:
    """At `at`, or right away."""
    before = await context.tx.value("select picture_id from promote.posts where id = :id", id=post)
    await context.tx.run(
        "update promote.posts set channels = :channels, state = case when :now then 'sending' else 'scheduled' end,"
        " goes_at = coalesce(:at, now()), went_at = case when :now then now() end, person_id = :person, picture_id = :picture where id = :id",
        id=post, channels=list(channels), now=at is None, at=at, person=context.person, picture=picture,
    )  # fmt: skip
    if before != picture:
        await _drop_picture(context, before)


async def take_back(context: Context, post: UUID) -> None:
    if (await to_change(context, post)).state == "scheduled":
        await context.tx.run("update promote.posts set state = 'draft', goes_at = null where id = :id", id=post)


async def went_out(context: Context, post: UUID, goes_on_at: datetime | None) -> None:
    """To everyone, or it goes on at a later time."""
    await context.tx.run(
        "update promote.posts set state = case when cast(:at as timestamptz) is null then 'done' else 'sending' end, goes_at = :at,"
        " went_at = coalesce(went_at, now()) where id = :id",
        id=post, at=goes_on_at,
    )  # fmt: skip


async def waits_for(context: Context, group: str) -> bool:
    """Whether a post still has to go to this group."""
    return bool(
        await context.tx.value(
            "select 1 from promote.posts where audience = :group and state in ('scheduled', 'sending') limit 1",
            group=group,
        )
    )
