"""What Kosh no longer needs. docs/security.md, section 9 says what is kept for how long."""

from itertools import count
from uuid import UUID

import structlog

from kosh import messaging
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.problems import Problem
from kosh.customers import people
from kosh.orders import requests

log = structlog.get_logger("kosh")

# Small portions, so that nobody at a till waits for this. What is left goes the next time.
PORTION = 1000
MOST_PORTIONS = 50


async def customer(context: Context, person: UUID) -> None:
    """Everything that says who they are goes, also from messages and orders. Bills stay, without the name."""
    mobile = await people.remove(context, person)
    if mobile:
        await messaging.forget(context, mobile)
        await requests.forget(context, mobile)
    context.changed("customers", "bills")


async def forget_old(database: Database) -> None:
    """For the clock. Running it twice changes nothing."""
    for step in count(1):
        for _ in range(MOST_PORTIONS):
            async with database.transaction() as tx:
                done = await tx.value("select core.forget(:step, :most)", step=step, most=PORTION)
            if done is None:
                return await _forget_guests(database)
            if done < PORTION:
                break


async def _forget_guests(database: Database) -> None:
    async with database.transaction() as tx:
        rows = await tx.all("select * from customers.no_longer_come()")
    for row in rows:
        try:
            async with database.transaction(row.restaurant_id) as tx:
                context = Context(tx, restaurant=row.restaurant_id)
                await customer(context, row.id)
            await context.after_saving()
        except Problem as problem:  # They came back this very moment.
            log.info("customer stays", reason=problem.detail)
