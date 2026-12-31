"""Guests whom the restaurant knows by their mobile number: visits, points, and bills that they pay later."""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any, NamedTuple
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found, refused

# Who comes often, who stopped coming, and who is new.
AWAY_AFTER = 45
GROUP = (
    f"case when c.visits >= 4 and c.last_visit_at < now() - interval '{AWAY_AFTER} days' then 'Not seen lately'"
    " when v.recent >= 4 then 'Regular'"
    # Every visit so far is a bill in Kosh, and the first one is not long ago.
    " when v.ever > 0 and v.ever >= c.visits and v.first_day > current_date - 30 then 'New' end"
)
SHOWN = (
    f"select c.id, c.mobile, c.name, c.note, c.visits, c.last_visit_at, {GROUP} as group_name,"  # noqa: S608
    # The dish of most of their bills, if they had it more than once.
    " (select l.name from billing.bills b join billing.bill_lines l on l.bill_id = b.id where b.customer_id = c.id"
    " and b.state in ('paid', 'on-account') group by l.name having count(distinct b.id) > 1"
    " order by count(distinct b.id) desc, l.name limit 1) as favourite,"
    # What the owner promised them, so that the cashier takes it off the bill.
    " (select i.percent || '% off until ' || to_char(i.valid_until, 'FMDD FMMonth') from customers.invitations i"
    " where i.customer_id = c.id and i.state = 'sent' and i.percent is not null and i.valid_until >= current_date"
    " order by i.decided_at desc limit 1) as offer,"
    " (select coalesce(sum(p.points), 0) from customers.points_entries p where p.customer_id = c.id) as points"
    " from customers.customers c cross join lateral (select count(*) as ever, min(b.business_day) as first_day,"
    "  count(*) filter (where b.business_day > current_date - 90) as recent"
    "  from billing.bills b where b.customer_id = c.id and b.state in ('paid', 'on-account')) v"
    " where"
)


class Loyalty(NamedTuple):
    is_on: bool
    paise_for_point: int
    points_for_rupee: int
    least_points: int
    # None: never.
    expires_after_months: int | None


class Due(NamedTuple):
    order: UUID
    at: datetime
    amount: int


async def find(context: Context, mobile: str) -> Row[Any] | None:
    return await context.tx.one(f"{SHOWN} c.archived_at is null and c.mobile = :mobile", mobile=mobile)


async def by_ids(context: Context, ids: Sequence[UUID]) -> dict[UUID, Row[Any]]:
    """Without those who were removed since: their old bills stay, but without a name."""
    rows = await context.tx.all(f"{SHOWN} c.archived_at is null and c.id = any(:ids)", ids=list(ids))
    return {row.id: row for row in rows}


async def get(context: Context, customer: UUID, *, lock: bool = False) -> Row[Any]:
    if lock:
        # Points and dues are added up while nobody else can add to them.
        await context.tx.run("select 1 from customers.customers where id = :id for update", id=customer)
    row = (await by_ids(context, [customer])).get(customer)
    if row is None:
        raise not_found("This customer")
    return row


async def add(context: Context, mobile: str, name: str) -> Row[Any]:
    """Someone who is already known stays as they are."""
    await context.tx.run(
        "insert into customers.customers (id, restaurant_id, mobile, name) values (:id, :restaurant, :mobile, :name)"
        " on conflict (restaurant_id, mobile) where archived_at is null do nothing",
        id=uuid7(), restaurant=context.restaurant_id, mobile=mobile, name=name or "Guest",
    )  # fmt: skip
    row = await find(context, mobile)
    if row is None:
        raise RuntimeError("The customer was just added")
    return row


async def visited(context: Context, customer: UUID, order: UUID, points_earned: int, points_used: int) -> None:
    await context.tx.run(
        "update customers.customers set visits = visits + 1, last_visit_at = greatest(last_visit_at, core.at()) where id = :id",
        id=customer,
    )
    await context.tx.run_each(
        "insert into customers.points_entries (id, restaurant_id, customer_id, points, kind, order_id)"
        " values (:id, :restaurant, :customer, :points, :kind, :order)",
        [
            {"id": uuid7(), "restaurant": context.restaurant_id, "customer": customer, "points": points, "kind": kind, "order": order}
            for kind, points in (("earned", points_earned), ("used", -points_used))
            if points
        ],
    )  # fmt: skip


async def not_a_visit(context: Context, customer: UUID) -> None:
    """The bill of a visit was voided."""
    await context.tx.run("update customers.customers set visits = greatest(visits - 1, 0) where id = :id", id=customer)


async def correct_points(context: Context, customer: UUID, order: UUID, left: int, total: int) -> None:
    """After money went back: points were earned only for what is left of the bill. Points that paid for it come back with the whole bill."""
    await context.tx.run(
        "insert into customers.points_entries (id, restaurant_id, customer_id, points, kind, order_id)"
        " select :id, :restaurant, :customer, wanted - now, 'correction', :order from ("
        "   select coalesce(sum(points) filter (where kind = 'earned'), 0) * :left / :total"
        "     + case when :left > 0 then coalesce(sum(points) filter (where kind = 'used'), 0) else 0 end as wanted,"
        "     coalesce(sum(points), 0) as now from customers.points_entries where order_id = :order) p where wanted <> now",
        id=uuid7(), restaurant=context.restaurant_id, customer=customer, order=order, left=left, total=total,
    )  # fmt: skip


async def loyalty(context: Context) -> Loyalty:
    row = await context.tx.one(
        "select is_on, paise_for_point, points_for_rupee, least_points, expires_after_months from customers.loyalty_programs"
    )
    return Loyalty(**row._asdict()) if row else Loyalty(False, 10_000, 4, 0, 12)


# ---------- paying later
async def dues(context: Context, customer: UUID) -> list[Due]:
    """Bills that this customer has not paid yet, oldest first."""
    rows = await context.tx.all(
        "select order_id, min(at) as at, sum(amount)::bigint as amount from customers.due_entries where customer_id = :id"
        " group by order_id having sum(amount) > 0 order by min(at), order_id",
        id=customer,
    )
    return [Due(row.order_id, row.at, row.amount) for row in rows]


async def all_dues(context: Context) -> dict[UUID, int]:
    """Everyone who owes something, for a till that may have to go on alone."""
    rows = await context.tx.all(
        "select customer_id, sum(amount)::bigint as amount from customers.due_entries group by customer_id having sum(amount) > 0"
    )
    return {row.customer_id: row.amount for row in rows}


async def owed_for(context: Context, order: UUID) -> int:
    """What is not paid yet of one bill."""
    amount: int = await context.tx.value(
        "select coalesce(sum(amount), 0)::bigint from customers.due_entries where order_id = :order", order=order
    )
    return amount


async def owe(context: Context, customer: UUID, order: UUID, payment: UUID, amount: int, day: date) -> None:
    """Less than nothing takes something off again."""
    await _add_entries(context, customer, payment, day, [(order, amount)])


async def pay_dues(context: Context, customer: UUID, payment: UUID, amount: int, day: date) -> None:
    """The oldest bill is paid first."""
    left, entries = amount, []
    for due in await dues(context, customer):
        part = min(due.amount, left)
        if part:
            entries.append((due.order, -part))
            left -= part
    if left:
        raise refused("This is more than the customer owes.")
    await _add_entries(context, customer, payment, day, entries)


async def _add_entries(
    context: Context, customer: UUID, payment: UUID, day: date, entries: Sequence[tuple[UUID, int]]
) -> None:
    await context.tx.run_each(
        "insert into customers.due_entries (id, restaurant_id, outlet_id, customer_id, order_id, payment_id, amount, business_day)"
        " values (:id, :restaurant, :outlet, :customer, :order, :payment, :amount, :day)",
        [
            {"id": uuid7(), "restaurant": context.restaurant_id, "outlet": context.outlet, "customer": customer, "order": order,
             "payment": payment, "amount": amount, "day": day}
            for order, amount in entries
        ],
    )  # fmt: skip


async def how_many(context: Context) -> int:
    many: int = await context.tx.value("select count(*) from customers.customers where archived_at is null")
    return many
