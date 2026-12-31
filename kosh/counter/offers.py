"""Sends posts to customers who agreed to offers: at once or at a time, and only so many a day."""

from collections.abc import Sequence
from datetime import datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Row

from kosh import messaging, promote
from kosh.core import audit
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import job
from kosh.core.problems import refused
from kosh.core.times import now
from kosh.counter import Here, here
from kosh.customers import people
from kosh.promote import instagram

# WhatsApp blocks numbers that write to too many people. A new business may start with 250 in 24 hours.
MOST_A_DAY = 250
# What is left of a large group waits for the next morning.
GOES_ON_AT = time(10)
FURTHEST = timedelta(days=61)


async def who_gets_it(context: Context, place: Here, group: str | None) -> Sequence[Row[Any]]:
    """People in the group who agreed to offers. It is looked up again when the post goes out."""
    if group is None:
        found = await people.everyone(context, place.zone, place.day)
    else:
        groups = await people.groups(context, place.zone, place.day)
        found = next((each.people for each in groups if each.id == group), [])
    return [person for person in found if person.agreed]


async def publish(
    context: Context, post: UUID, channels: Sequence[str], at: datetime | None, picture: UUID | None = None
) -> None:
    row, place = await promote.to_change(context, post), await here(context)
    if at and at <= place.at:
        raise refused("This time is over. Choose a later one.")
    if at and at > place.at + FURTHEST:
        raise refused("Choose a time in the next 60 days.")
    getting = len(await who_gets_it(context, place, row.audience)) if "whatsapp" in channels else 0
    if "whatsapp" in channels and not getting:
        raise refused("Nobody here agreed to offers yet. Set the tick on their page in Customers first.")
    if "instagram" in channels:
        await instagram.check_ready(context, picture)
    await promote.goes_out(context, post, channels, at, picture)
    local = at and at.astimezone(ZoneInfo(place.zone))
    await audit.note(
        context, "offer.approved", subject=post,
        after={"name": row.poster["headline"] or row.offer, "people": getting, "day": f"{local.day} {local:%B}" if local else "", "instagram": "instagram" in channels},
    )  # fmt: skip
    if at is None:
        await context.later("offers.send", post=str(post))
    context.changed("promote")


def _words(post: Row[Any]) -> str:
    said = {"english": [post.caption], "hindi": [post.caption_hindi], "both": [post.caption, post.caption_hindi]}
    return "\n\n".join(said[post.language])


@job("offers.send")
async def send(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    """It may run twice: nobody gets the same post again."""
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant)
        post = await promote.lock(context, UUID(details["post"]))
        if post is None or post.goes_at is None or post.goes_at > now():
            return
        context.outlet, context.person = post.outlet_id, post.person_id
        place = await here(context)
        if "instagram" in post.channels:
            await instagram.hand_over(context, post.id)
        midnight = datetime.combine(place.calendar_day, time(), ZoneInfo(place.zone))
        left_today = MOST_A_DAY - await messaging.offers_since(context, midnight)
        have_it = await messaging.who_has(context, post.id)
        getting = await who_gets_it(context, place, post.audience) if "whatsapp" in post.channels else []
        waiting = [each for each in getting if each.mobile not in have_it]
        for person in waiting[: max(0, left_today)]:
            await messaging.write_down(context, "offer", post.id, person.mobile, _words(post))
        goes_on = len(waiting) > left_today
        tomorrow = datetime.combine(place.calendar_day + timedelta(days=1), GOES_ON_AT, ZoneInfo(place.zone))
        await promote.went_out(context, post.id, tomorrow if goes_on else None)
        context.changed("promote")
    await context.after_saving()


async def look_at_posts(database: Database) -> None:
    """For the clock: posts whose time has come, and those that go on today."""
    async with database.transaction() as tx:
        rows = await tx.all("select * from promote.posts_to_send()")
    for row in rows:
        await send(database, row.restaurant_id, {"post": str(row.id)})
