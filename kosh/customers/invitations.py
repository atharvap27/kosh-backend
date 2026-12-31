"""Customers who used to come and stopped, and what the owner writes to each of them. docs/ai-pos.md, section 13."""

from collections.abc import Sequence
from datetime import date
from typing import Any, NamedTuple
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found

# Someone is missing after twice their usual time, but nobody after a few days.
TIMES_USUAL, LEAST_DAYS, VISITS_FOR_A_HABIT = 2, 14, 3
# Without enough bills in Kosh, someone who came often is missing after so many days.
AWAY_AFTER, VISITS_BEFORE = 45, 4
# Whoever got a message, or whose message the owner did not want, is left alone for so long.
PAUSE_DAYS = 60
# A visit counts as a result for so long.
RESULT_DAYS = 30
# Kosh stopped in the middle.
GIVEN_UP_MINUTES = 10


class Rhythm(NamedTuple):
    # Usual days between two visits. None if Kosh does not know it.
    every: int | None
    away: int


async def rhythms(context: Context, today: date) -> dict[UUID, Rhythm]:
    """Customers who are missing for longer than usual, each measured by their own habit."""
    rows = await context.tx.all(
        "with days as (select distinct customer_id, business_day as day from billing.bills"
        "  where customer_id is not null and state in ('paid', 'on-account', 'unpaid')),"
        " gaps as (select customer_id, day, day - lag(day) over (partition by customer_id order by day) as gap from days),"
        " habits as (select customer_id, count(*) as visits, max(day) as last,"
        "  round(percentile_cont(0.5) within group (order by gap))::integer as every from gaps group by 1)"
        " select c.id, case when h.visits >= :habit then h.every end as every,"
        "  cast(:today as date) - greatest(h.last, c.last_visit_at::date) as away, c.visits"
        " from customers.customers c left join habits h on h.customer_id = c.id"
        " where c.archived_at is null and c.last_visit_at is not null",
        today=today, habit=VISITS_FOR_A_HABIT,
    )  # fmt: skip
    return {
        row.id: Rhythm(row.every, row.away)
        for row in rows
        if (row.every and row.away > max(TIMES_USUAL * row.every, LEAST_DAYS))
        or (row.every is None and row.visits >= VISITS_BEFORE and row.away > AWAY_AFTER)
    }


async def left_alone(context: Context) -> set[UUID]:
    rows = await context.tx.all(
        "select distinct customer_id from customers.invitations where state = 'waiting' or decided_at > now() - make_interval(days => :days)",
        days=PAUSE_DAYS,
    )
    return {row.customer_id for row in rows}


async def last_rating(context: Context, customer: UUID) -> Row[Any] | None:
    return await context.tx.one(
        "select f.stars, f.reasons, f.words from customers.feedback f join billing.bills b on b.order_id = f.order_id"
        " where b.customer_id = :id order by f.at desc limit 1",
        id=customer,
    )


class Written(NamedTuple):
    customer: UUID
    reason: str
    percent: int | None
    message: str


async def add(context: Context, written: Sequence[Written], until: date) -> None:
    await context.tx.run_each(
        "insert into customers.invitations (id, restaurant_id, customer_id, reason, percent, message, valid_until)"
        " values (:id, :restaurant, :customer, :reason, :percent, :message, :until)"
        " on conflict (customer_id) where state = 'waiting' do nothing",
        [{"id": uuid7(), "restaurant": context.restaurant_id, "until": until, **each._asdict()} for each in written],
    )


async def every(context: Context) -> Sequence[Row[Any]]:
    """Those that wait, and those sent in the last 90 days with what came of them."""
    return await context.tx.all(
        "select i.id, i.customer_id, c.name, c.mobile, c.visits, i.reason, i.percent, i.message, i.valid_until, i.state, i.decided_at,"
        " back.day as came_back, back.spent"
        " from customers.invitations i join customers.customers c on c.id = i.customer_id"
        " left join lateral (select min(b.business_day) as day, sum(e.total)::bigint as spent from billing.bills b"
        "  join billing.sales_entries e on e.bill_id = b.id where i.state = 'sent' and b.customer_id = i.customer_id"
        "  and b.finished_at between i.decided_at and i.decided_at + make_interval(days => :days)) back on true"
        " where c.archived_at is null and (i.state = 'waiting' or (i.state = 'sent' and i.decided_at > now() - interval '90 days'))"
        " order by i.decided_at desc nulls first, i.written_at, i.id",
        days=RESULT_DAYS,
    )


async def reword(context: Context, invitation: UUID, message: str) -> None:
    await _change(context, invitation, "message = :message", message=message)


async def decide(context: Context, invitation: UUID, state: str) -> Row[Any]:
    """Returns `customer_id` and the `message`."""
    await _change(
        context, invitation, "state = :state, decided_at = now(), decided_by = :person",
        state=state, person=context.person,
    )  # fmt: skip
    row = await context.tx.one("select customer_id, message from customers.invitations where id = :id", id=invitation)
    if row is None:
        raise not_found("This message")
    return row


async def _change(context: Context, invitation: UUID, what: str, **values: object) -> None:
    changed = await context.tx.run(
        f"update customers.invitations set {what} where id = :id and state = 'waiting'",  # noqa: S608
        id=invitation, **values,
    )  # fmt: skip
    if not changed:
        raise not_found("This message")


async def forget(context: Context, customer: UUID) -> None:
    """The owner may have written a name into the message."""
    await context.tx.run("delete from customers.invitations where customer_id = :id", id=customer)


# ---------- while Kosh writes
async def start(context: Context) -> bool:
    """False if it is writing already."""
    return bool(
        await context.tx.run(
            "insert into customers.invitation_runs (restaurant_id) values (:restaurant)"
            " on conflict (restaurant_id) do update set started_at = now(), ended_at = null, problem = null"
            " where invitation_runs.ended_at is not null or invitation_runs.started_at < now() - make_interval(mins => :minutes)",
            restaurant=context.restaurant_id,
            minutes=GIVEN_UP_MINUTES,
        )
    )


async def end(context: Context, problem: str | None) -> None:
    await context.tx.run("update customers.invitation_runs set ended_at = now(), problem = :problem", problem=problem)


async def last_run(context: Context) -> Row[Any] | None:
    """`is_running`, `started_at` and the `problem` of the last time."""
    return await context.tx.one(
        "select ended_at is null and started_at > now() - make_interval(mins => :minutes) as is_running, started_at, problem"
        " from customers.invitation_runs",
        minutes=GIVEN_UP_MINUTES,
    )
