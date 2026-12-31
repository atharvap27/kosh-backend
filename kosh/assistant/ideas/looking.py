"""Once a day Kosh looks at each outlet, and whenever the owner asks: it learns from its older ideas, and thinks of new ones."""

from datetime import timedelta
from uuid import UUID

import structlog

from kosh import ai
from kosh.ai import briefings, ideas
from kosh.assistant import advice, cooking, winning
from kosh.assistant.agent import gathering, learning, thinking
from kosh.assistant.ideas import finding, offers
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import job
from kosh.core.problems import Problem
from kosh.core.redis import limit
from kosh.counter import here
from kosh.promote import suggested
from kosh.stock import recipes

TRIES_A_DAY = 8
log = structlog.get_logger("kosh")


async def look(database: Database, restaurant: UUID, outlet: UUID) -> int:
    """How many new ideas there are. Gemini is asked between two transactions, because it may take long."""
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        place = await here(context)
        await learning.learn(context, place)
        seen = await finding.start(context, place)
        found = await finding.find(seen) if seen else []
        if seen:
            await suggested.replace_open(context, await offers.find(seen, await suggested.refused(context)))
            context.changed("promote")
        known = await gathering.gather(context, place, found) if ai.is_connected() else None
        # Yesterday's words may be about ratings that are too old by now.
        await advice.ask(context)
    await context.after_saving()
    thoughts, problem, again = thinking.Thoughts([], found), None, False
    if known:
        try:
            thoughts = await thinking.think(database, restaurant, known)
        except ai.NoAnswer as error:
            # What our own code found is still true.
            problem, again = error.detail, error.code == "ai-busy" and await _may_try_again(outlet)
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        await ideas.add(context, thoughts.ideas)
        if thoughts.insights:
            await briefings.save(context, place.opening_day, thoughts.insights)
        day = (await here(context)).calendar_day
        # If Google was only busy, the clock tries again in a few minutes.
        await ideas.looked(context, day - timedelta(days=1) if again else day)
        if problem:
            await ideas.look_failed(context, problem)
        elif ai.is_connected():
            await winning.ask_each_week(context, day)
            if await recipes.any_recipe(context):
                # Whoever works with recipes gets one for each new dish.
                await cooking.ask(context)
        context.changed("ideas")
    await context.after_saving()
    return len(thoughts.ideas)


async def _may_try_again(outlet: UUID) -> bool:
    try:
        await limit(f"busy-look:{outlet}", TRIES_A_DAY, 86_400, "")
    except Problem:
        return False
    return True


@job("ideas.look")
async def look_now(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    if restaurant is None:
        return
    outlet = UUID(details["outlet"])
    try:
        await look(database, restaurant, outlet)
    except Exception as error:
        log.error("no ideas for an outlet", outlet=str(outlet), exc_info=error)
        async with database.transaction(restaurant) as tx:
            context = Context(tx, restaurant=restaurant, outlet=outlet)
            await ideas.look_failed(context, "Something went wrong while Kosh was thinking. Try again later.")
            context.changed("ideas")
        await context.after_saving()


async def look_everywhere(database: Database) -> None:
    """For the clock. It looks often, because a free server is not awake every night, but at each outlet once a day."""
    async with database.transaction() as tx:
        rows = await tx.all("select * from ai.outlets_to_look_at()")
    for row in rows:
        try:
            await look(database, row.restaurant_id, row.outlet_id)
        except Exception as error:
            log.error("no ideas for an outlet", outlet=str(row.outlet_id), exc_info=error)
            async with database.transaction(row.restaurant_id) as tx:
                context = Context(tx, restaurant=row.restaurant_id, outlet=row.outlet_id)
                await ideas.looked(context, (await here(context)).calendar_day)
