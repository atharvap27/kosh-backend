"""What the owner decides about an idea. An approval starts something, and stopping it puts that back."""

from dataclasses import replace
from datetime import date, timedelta
from typing import Any, NamedTuple
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh import promote, restaurants, staff
from kosh.ai import ideas, lessons
from kosh.assistant.ideas import showing, starting
from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import refused
from kosh.counter import Here, here, offers, team

LONGEST = timedelta(days=366)


class Wish(NamedTuple):
    message: str | None
    when: str
    # Null for all outlets.
    outlet: UUID | None
    until: date
    extra: bool
    price: int | None = None


async def approve(context: Context, idea: UUID, wish: Wish) -> None:
    row = await ideas.lock(context, idea)
    if row.state == "approved":
        raise refused("You approved this already.")
    own = replace(context, outlet=row.outlet_id)
    place = await here(own)
    plan = showing.plan_of(row, place.calendar_day)
    if wish.when not in plan.when:
        raise refused("This idea is from an earlier day. Choose again when it should start.")
    if wish.outlet != row.outlet_id and not plan.is_everywhere:
        raise refused(f"This idea comes from the numbers of {row.outlet}, so it only works there.")
    if wish.outlet and wish.outlet not in [outlet for outlet, _ in await restaurants.outlets(context)]:
        raise refused("Choose one of your outlets.")
    if not place.opening_day < wish.until <= place.opening_day + LONGEST:
        raise refused("Choose a last day after today, and within a year.")
    if plan.message and not (wish.message or "").strip():
        raise refused("Write the words first.")
    if plan.price and not wish.price:
        raise refused("Type the price.")
    made: dict[str, object] = {}
    when = wish.when
    if row.kind == "extra-captain" and wish.extra:
        made = await _change_roster(own, place, row.facts["weekday"])
    if row.kind == "invite-back":
        day = showing.send_times(place.calendar_day)[wish.when]
        when, made = showing.when_text(day), {"post": str(await _invite(own, place, wish.message or "", day))}
    if row.kind == "buy-less":
        made = {"every order": wish.when != plan.when[0]}
    if row.goal:
        made = await starting.start(own, row, (wish.message or "").strip(), wish.price, wish.until, extra=wish.extra)
    saved = {
        "message": wish.message if plan.message else None, "when": when, "outlet": str(wish.outlet) if wish.outlet else None,
        "until": wish.until.isoformat(), "extra": wish.extra and plan.extra is not None,
        "price": wish.price if plan.price else None,
    }  # fmt: skip
    await ideas.approve(context, idea, saved, made, place.opening_day)
    await audit.note(context, "idea.approved", subject=idea, after={"title": row.title})
    context.changed("ideas", "stock", "bills", "menu")


async def dismiss(context: Context, idea: UUID, because: str) -> None:
    row = await ideas.lock(context, idea)
    place = await here(replace(context, outlet=row.outlet_id))
    if row.state == "approved":
        await _stop(replace(context, outlet=row.outlet_id), row, place)
    await ideas.dismiss(context, idea, because, place.opening_day)
    # So that Kosh does not think of the same thing again.
    lesson = f"The owner did not want “{row.title}”: {because}"
    await lessons.learn(replace(context, outlet=row.outlet_id), "dismissed", lesson, idea)
    context.changed("ideas", "stock", "bills", "menu")


async def bring_back(context: Context, idea: UUID) -> None:
    """Stops an approved idea, or forgives a dismissed one. It waits for the owner again."""
    row = await ideas.lock(context, idea)
    if row.state == "approved":
        own = replace(context, outlet=row.outlet_id)
        await _stop(own, row, await here(own))
        await audit.note(context, "idea.stopped", subject=idea, after={"title": row.title})
    await ideas.bring_back(context, row)
    await lessons.forget_idea(context, idea)
    context.changed("ideas", "stock", "bills", "menu")


# ---------- what an approval starts
async def _change_roster(context: Context, place: Here, weekday: int) -> dict[str, object]:
    """Puts a captain who is off on the next such evening. If all of them work already, the roster stays."""
    ahead = (weekday - place.opening_day.weekday()) % 7 or 7
    day = place.opening_day + timedelta(days=ahead)
    monday = day - timedelta(days=weekday)
    captains = [row.id for row in await team.members(context, place) if row.left_on is None and row.title == "Captain"]
    planned = await staff.shifts(context, captains, monday)
    free = next((person for person in captains if planned[person][weekday] == "off"), None)
    if free is None:
        return {}
    await team.set_shift(context, free, day, "evening")
    return {"person": str(free), "day": day.isoformat()}


async def _invite(context: Context, place: Here, message: str, day: date) -> UUID:
    post = uuid7()
    poster = {"headline": "We miss you", "lines": place.details.name, "headline_hindi": "", "lines_hindi": "", "design": 0, "dishes": [0, 0]}  # fmt: skip
    await promote.save(context, post, promote.Draft("Come back and see us", "english", message.strip(), "", poster, None, ["whatsapp"], "away"))  # fmt: skip
    await offers.publish(context, post, ["whatsapp"], showing.at(day, place.zone))
    return post


async def _stop(context: Context, row: Row[Any], place: Here) -> None:
    made = row.made or {}
    if row.goal:
        await starting.stop(context, made)
    if "post" in made:
        post = await promote.lock(context, UUID(made["post"]))
        if post is not None and post.state not in ("draft", "scheduled"):
            raise refused("The messages were written down already, so there is nothing left to stop.")
        if post is not None:
            await promote.take_back(context, post.id)
            await promote.delete(context, post.id)
            context.changed("promote")
    if "person" in made and date.fromisoformat(made["day"]) > place.opening_day:
        await team.set_shift(context, UUID(made["person"]), date.fromisoformat(made["day"]), "off")


# ---------- where approved ideas count
async def suggested_with(context: Context, today: date, *, on_the_guest_menu: bool = False) -> dict[UUID, UUID]:
    """For a dish, the one that Kosh offers with it because the owner approved that."""
    rows = await ideas.running(context, "pair", today)
    return {
        UUID(row.facts["dishId"]): UUID(row.facts["otherId"])
        for row in rows
        if row.plan["extra"] or not on_the_guest_menu
    }
