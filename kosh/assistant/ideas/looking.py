"""Once a day Kosh looks at each outlet: for ideas, and for offers that are worth a post."""

from uuid import UUID

import structlog

from kosh.ai import ideas
from kosh.assistant import advice
from kosh.assistant.ideas import finding, offers
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.counter import here
from kosh.promote import suggested

log = structlog.get_logger("kosh")


async def look(database: Database, restaurant: UUID, outlet: UUID) -> int:
    """How many new ideas there are. Gemini is asked between two transactions, because it may take long."""
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        seen = await finding.start(context, await here(context))
        found = await finding.find(seen) if seen else []
        if seen:
            await suggested.replace_open(context, await offers.find(seen, await suggested.refused(context)))
            context.changed("promote")
        # Yesterday's words may be about ratings that are too old by now.
        await advice.ask(context)
    await context.after_saving()
    worded = [await finding.worded(database, restaurant, idea) for idea in found]
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        await ideas.add(context, worded)
        await ideas.looked(context, (await here(context)).calendar_day)
        if worded:
            context.changed("ideas")
    await context.after_saving()
    return len(worded)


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
