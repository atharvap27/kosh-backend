"""What Kosh no longer needs. docs/security.md, section 9 says what is kept for how long."""

from uuid import UUID

import structlog

from kosh import messaging
from kosh.core.context import Context
from kosh.core.database import Database, Transaction
from kosh.core.problems import Problem
from kosh.customers import feedback, invitations, people
from kosh.floor import waitlist
from kosh.orders import requests

log = structlog.get_logger("kosh")

# Small portions, so that nobody at a till waits for this. What is left goes the next time.
PORTION = 1000
MOST_PORTIONS = 200


async def customer(context: Context, person: UUID) -> None:
    """Everything that says who they are goes, also from messages and orders. Bills stay, without the name."""
    mobile = await people.remove(context, person)
    if mobile:
        await feedback.forget(context, person)
        await invitations.forget(context, person)
        await messaging.forget(context, mobile)
        await requests.forget(context, mobile)
        await waitlist.forget(context, mobile)
    context.changed("customers", "bills")


async def forget_old(database: Database) -> None:
    """For the clock. Running it twice changes nothing."""
    step = 1
    for _ in range(MOST_PORTIONS):
        async with database.transaction() as tx:
            goes_on = await _portion(tx, step)
        if goes_on is None:
            return await _forget_people(database)
        step = goes_on


async def _portion(tx: Transaction, step: int) -> int | None:
    """Goes through the steps until enough is done. Returns where to go on, or None after the last step."""
    room = PORTION
    while True:
        done = await tx.value("select core.forget(:step, :most)", step=step, most=room)
        if done is None:
            return None
        room -= done
        if room <= 0:
            return step
        step += 1


async def _forget_people(database: Database) -> None:
    async with database.transaction() as tx:
        await tx.run("select staff.forget_salary_accounts()")
        rows = await tx.all("select * from customers.no_longer_come()")
    for row in rows:
        try:
            async with database.transaction(row.restaurant_id) as tx:
                context = Context(tx, restaurant=row.restaurant_id)
                await customer(context, row.id)
            await context.after_saving()
        except Problem as problem:  # They came back this very moment.
            log.info("customer stays", reason=problem.detail)
