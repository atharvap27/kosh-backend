"""What guests say after they paid: stars, what went wrong, and their own words. One rating for each bill.

Every rating is public, whatever the stars. Only words can be hidden, and guests read why.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Row

from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import not_found

type HideReason = Literal["insults", "private"]
type Reason = Literal["waited", "cold", "taste", "service", "dirty", "price"]
# From so many stars on, a guest was happy.
HAPPY = 4


@dataclass(frozen=True)
class Said:
    """What a guest sends."""

    stars: int
    reasons: Sequence[Reason]
    words: str
    # The phone told the guest that everyone can read it.
    is_public: bool
    shows_name: bool


async def give(context: Context, order: UUID, said: Said, day: date) -> bool:
    """False if someone at the table rated this bill already."""
    return bool(
        await context.tx.run(
            "insert into customers.feedback (order_id, restaurant_id, outlet_id, stars, reasons, words, business_day, is_public, shows_name)"
            " values (:order, :restaurant, :outlet, :stars, :reasons, :words, :day, :is_public, :shows_name) on conflict do nothing",
            order=order, restaurant=context.restaurant_id, outlet=context.outlet, stars=said.stars,
            reasons=sorted(set(said.reasons)) if said.stars < HAPPY else [], words=said.words, day=day,
            is_public=said.is_public, shows_name=said.shows_name,
        )
    )  # fmt: skip


async def rated(context: Context, orders: Sequence[UUID]) -> set[UUID]:
    rows = await context.tx.all(
        "select order_id from customers.feedback where order_id = any(:orders)", orders=list(orders)
    )
    return {row.order_id for row in rows}


_AVERAGE = "select count(*) as guests, coalesce(round(avg(stars), 1), 0)::float as average from customers.feedback where outlet_id = :outlet"


async def average(context: Context, since: date) -> tuple[int, float]:
    """How many guests rated since that day, and their average. Every rating counts."""
    row: Any = await context.tx.one(f"{_AVERAGE} and business_day >= :since", outlet=context.outlet_id, since=since)
    return row.guests, row.average


async def not_happy(context: Context, since: date) -> Sequence[Row[Any]]:
    """The newest first, with the bill and the dishes on it. `customer_id` and `visits` only if the restaurant knows them."""
    return await _with_bills(context, "f.business_day >= :since and f.stars < :happy", 100, since=since, happy=HAPPY)


async def between(context: Context, first: date, last: date) -> Sequence[Row[Any]]:
    """All ratings of these days, the same way."""
    return await _with_bills(context, "f.business_day between :first and :last", 1000, first=first, last=last)


async def newest(context: Context, most: int) -> Sequence[Row[Any]]:
    """All ratings, the same way."""
    return await _with_bills(context, "true", most)


async def _with_bills(context: Context, which: str, most: int, **values: Any) -> Sequence[Row[Any]]:
    return await context.tx.all(
        "select f.order_id, f.stars, f.reasons, f.words, f.at, f.business_day, f.is_public, f.hidden,"  # noqa: S608
        " n.short, b.place, c.id as customer_id,"
        " coalesce(c.visits, 0) as visits, array(select l.name from billing.bill_lines l where l.bill_id = b.id"
        "  group by 1 order by max(l.unit_price) desc, 1) as dishes"
        " from customers.feedback f join billing.bills b on b.order_id = f.order_id and b.state in ('paid', 'on-account', 'unpaid')"
        " join billing.bill_numbers n on n.id = b.number_id"
        " left join customers.customers c on c.id = b.customer_id and c.archived_at is null"
        f" where f.outlet_id = :outlet and {which} order by f.at desc, f.order_id limit :most",
        outlet=context.outlet_id, most=most, **values,
    )  # fmt: skip


async def hide(context: Context, order: UUID, why: HideReason | None) -> None:
    """Hides the words of a public rating, or shows them again."""
    changed = await context.tx.run(
        "update customers.feedback set hidden = :why where order_id = :order and outlet_id = :outlet and is_public and words <> ''",
        why=why, order=order, outlet=context.outlet_id,
    )  # fmt: skip
    if not changed:
        raise not_found("This comment")
    await audit.note(context, "comment.hidden" if why else "comment.shown", subject=order, after={"why": why})


# ---------- what everyone can read
async def public_average(context: Context) -> tuple[int, float]:
    row: Any = await context.tx.one(f"{_AVERAGE} and is_public", outlet=context.outlet_id)
    return row.guests, row.average


async def public(context: Context, most: int) -> Sequence[Row[Any]]:
    """The newest first. Never the table, the bill or the time. `name` is the first name, if the guest wanted it there."""
    return await context.tx.all(
        "select f.stars, f.reasons, case when f.hidden is null then f.words else '' end as words, f.hidden, f.business_day,"
        " nullif(split_part(c.name, ' ', 1), '') as name from customers.feedback f"
        " left join orders.orders o on o.id = f.order_id and f.shows_name"
        " left join customers.customers c on c.id = o.customer_id and c.archived_at is null"
        " where f.outlet_id = :outlet and f.is_public order by f.at desc, f.order_id limit :most",
        outlet=context.outlet_id, most=most,
    )  # fmt: skip


async def forget(context: Context, customer: UUID) -> None:
    """The words may say who they are. The stars stay."""
    await context.tx.run(
        "update customers.feedback set words = '', hidden = null where words <> ''"
        " and order_id in (select id from orders.orders where customer_id = :customer)",
        customer=customer,
    )
