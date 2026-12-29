"""What guests say after they paid: stars, what went wrong, and their own words. One rating for each bill."""

from collections.abc import Sequence
from datetime import date
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Row

from kosh.core.context import Context

type Reason = Literal["waited", "cold", "taste", "service", "dirty", "price"]
# From so many stars on, a guest was happy.
HAPPY = 4


async def give(context: Context, order: UUID, stars: int, reasons: Sequence[Reason], words: str, day: date) -> bool:
    """False if someone at the table rated this bill already."""
    return bool(
        await context.tx.run(
            "insert into customers.feedback (order_id, restaurant_id, outlet_id, stars, reasons, words, business_day)"
            " values (:order, :restaurant, :outlet, :stars, :reasons, :words, :day) on conflict do nothing",
            order=order, restaurant=context.restaurant_id, outlet=context.outlet, stars=stars,
            reasons=sorted(set(reasons)) if stars < HAPPY else [], words=words, day=day,
        )
    )  # fmt: skip


async def rated(context: Context, orders: Sequence[UUID]) -> set[UUID]:
    rows = await context.tx.all(
        "select order_id from customers.feedback where order_id = any(:orders)", orders=list(orders)
    )
    return {row.order_id for row in rows}


async def average(context: Context, since: date) -> tuple[int, float]:
    """How many guests rated since that day, and their average. Every rating counts."""
    row: Any = await context.tx.one(
        "select count(*) as guests, coalesce(round(avg(stars), 1), 0)::float as average from customers.feedback"
        " where outlet_id = :outlet and business_day >= :since",
        outlet=context.outlet_id, since=since,
    )  # fmt: skip
    return row.guests, row.average


async def not_happy(context: Context, since: date) -> Sequence[Row[Any]]:
    """The newest first, with the bill and the dishes on it. `customer_id` and `visits` only if the restaurant knows them."""
    return await context.tx.all(
        "select f.order_id, f.stars, f.reasons, f.words, f.at, f.business_day, n.short, b.place, c.id as customer_id,"
        " coalesce(c.visits, 0) as visits, array(select l.name from billing.bill_lines l where l.bill_id = b.id"
        "  group by 1 order by max(l.unit_price) desc, 1) as dishes"
        " from customers.feedback f join billing.bills b on b.order_id = f.order_id and b.state in ('paid', 'on-account')"
        " join billing.bill_numbers n on n.id = b.number_id"
        " left join customers.customers c on c.id = b.customer_id and c.archived_at is null"
        " where f.outlet_id = :outlet and f.business_day >= :since and f.stars < :happy order by f.at desc limit 100",
        outlet=context.outlet_id, since=since, happy=HAPPY,
    )  # fmt: skip


async def forget(context: Context, customer: UUID) -> None:
    """The words may say who they are. The stars stay."""
    await context.tx.run(
        "update customers.feedback set words = '' where words <> ''"
        " and order_id in (select id from orders.orders where customer_id = :customer)",
        customer=customer,
    )
