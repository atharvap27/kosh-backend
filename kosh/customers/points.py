"""Points that nobody used in time."""

from uuid import uuid7

from kosh.core.context import Context
from kosh.core.database import Database


async def let_run_out(database: Database) -> None:
    """For the clock. What was used or taken back counts against the oldest points, so running it twice changes nothing."""
    async with database.transaction() as tx:
        rows = await tx.all("select * from customers.points_to_expire()")
    for row in rows:
        async with database.transaction(row.restaurant_id) as tx:
            context = Context(tx, restaurant=row.restaurant_id)
            # Nobody uses the points at the till in the meantime.
            await tx.run("select 1 from customers.customers where id = :id for update", id=row.customer_id)
            await tx.run(
                "insert into customers.points_entries (id, restaurant_id, customer_id, points, kind)"
                " select :id, :restaurant, :customer, -left_over, 'expired' from ("
                "   select sum(p.points) filter (where p.points > 0 and p.at < now() - make_interval(months => l.expires_after_months))"
                "     + coalesce(sum(p.points) filter (where p.points < 0), 0) as left_over"
                "   from customers.points_entries p join customers.loyalty_programs l on l.restaurant_id = p.restaurant_id"
                "   where p.customer_id = :customer and l.is_on and l.expires_after_months is not null) o where left_over > 0",
                id=uuid7(), restaurant=row.restaurant_id, customer=row.customer_id,
            )  # fmt: skip
            context.changed("customers")
        await context.after_saving()
