"""Every sales figure in Kosh: the till's day, the dashboard, the reports and Ask Kosh all add up what this file returns.

A bill counts for the day on which it was finished. A credit note takes its amount away from the day on which it was made,
so the figures of a closed day never change. A bill that was voided within the period does not count as a bill any more.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Row

from kosh.core.context import Context

SOLD = "('paid', 'on-account', 'unpaid')"


@dataclass(frozen=True)
class Period:
    """The days from `first` to `last` at some outlets. With `until`, only what happened before that moment."""

    outlets: Sequence[UUID]
    first: date
    last: date
    until: datetime | None = None

    @property
    def values(self) -> dict[str, object]:
        return {"outlets": list(self.outlets), "first": self.first, "last": self.last, "until": self.until}


# Lines of billing.sales_entries.
_WITHIN = (
    "e.outlet_id = any(:outlets) and e.day between :first and :last"
    " and coalesce(e.at < cast(:until as timestamptz), true)"
)
# Bills that were finished in the period and are not void at its end.
COUNTED = (
    f"b.outlet_id = any(:outlets) and b.business_day between :first and :last and b.state in {SOLD}"
    " and coalesce(b.finished_at < cast(:until as timestamptz), true)"
    " and not exists (select from billing.credit_notes v where v.bill_id = b.id and v.kind = 'void'"
    " and v.business_day <= :last and coalesce(v.issued_at < cast(:until as timestamptz), true))"
)


async def sales(context: Context, period: Period) -> dict[UUID, Row[Any]]:
    """What each outlet sold: `bills`, `guests`, `before_tax`, `cgst`, `sgst`, `round_off`, `total` and `discounts`."""
    rows = await context.tx.all(
        "select o.id as outlet, coalesce(c.bills, 0) as bills, coalesce(c.guests, 0) as guests, s.* from unnest(cast(:outlets as uuid[])) as o(id)"  # noqa: S608
        " cross join lateral (select coalesce(sum(e.taxable), 0)::bigint as before_tax, coalesce(sum(e.cgst), 0)::bigint as cgst,"
        " coalesce(sum(e.sgst), 0)::bigint as sgst, coalesce(sum(e.round_off), 0)::bigint as round_off,"
        " coalesce(sum(e.total), 0)::bigint as total, coalesce(sum(e.discounts), 0)::bigint as discounts"
        f" from billing.sales_entries e where e.outlet_id = o.id and {_WITHIN}) s"
        " left join (select b.outlet_id, count(*) as bills, sum(greatest(b.guests, 1))::bigint as guests"
        f" from billing.bills b where {COUNTED} group by 1) c on c.outlet_id = o.id",
        **period.values,
    )
    return {row.outlet: row for row in rows}


async def sales_of_day(context: Context, outlet: UUID, day: date) -> Row[Any]:
    return (await sales(context, Period([outlet], day, day)))[outlet]


async def by_day(context: Context, period: Period) -> Sequence[Row[Any]]:
    """`outlet`, `day`, `bills`, `taxable`, `cgst`, `sgst`, `round_off` and `total`. Days without any sale are left out."""
    return await context.tx.all(
        "select e.outlet_id as outlet, e.day, count(*) filter (where e.kind = 'sale') as bills, sum(e.taxable)::bigint as taxable,"  # noqa: S608
        " sum(e.cgst)::bigint as cgst, sum(e.sgst)::bigint as sgst, sum(e.round_off)::bigint as round_off, sum(e.total)::bigint as total"
        f" from billing.sales_entries e where {_WITHIN} group by 1, 2 order by 2, 1",
        **period.values,
    )


async def by_hour(context: Context, period: Period, zone: str) -> dict[int, int]:
    """Sales by the hour of the clock. A credit note counts for the hour of its bill, so no hour goes below zero."""
    rows = await context.tx.all(
        "select extract(hour from b.finished_at at time zone :zone)::integer as hour, sum(e.total)::bigint as total"  # noqa: S608
        f" from billing.sales_entries e join billing.bills b on b.id = e.bill_id where {_WITHIN} and b.business_day between :first and :last"
        " group by 1",
        **period.values, zone=zone,
    )  # fmt: skip
    return {row.hour: row.total for row in rows}


async def by_hour_of_day(context: Context, period: Period, zone: str, hours: tuple[int, int]) -> dict[date, int]:
    """What each day sold between two hours of the clock."""
    rows = await context.tx.all(
        "select b.business_day as day, sum(b.total)::bigint as total from billing.bills b"  # noqa: S608
        f" where {COUNTED} and extract(hour from b.finished_at at time zone :zone) >= :from"
        " and extract(hour from b.finished_at at time zone :zone) < :to group by 1",
        **period.values, **{"zone": zone, "from": hours[0], "to": hours[1]},
    )  # fmt: skip
    return {row.day: row.total for row in rows}


async def by_weekday_and_hour(context: Context, period: Period, zone: str) -> Sequence[Row[Any]]:
    """`weekday`, with Monday as 0, `hour` of the clock, `bills` and `total`."""
    return await context.tx.all(
        "select extract(isodow from b.business_day)::integer - 1 as weekday, extract(hour from b.finished_at at time zone :zone)::integer as hour,"  # noqa: S608
        f" count(*) as bills, sum(b.total)::bigint as total from billing.bills b where {COUNTED} group by 1, 2 order by 1, 2",
        **period.values, zone=zone,
    )  # fmt: skip


async def known_guests(context: Context, period: Period) -> tuple[int, int]:
    """How many known customers came, and how many of them had been here before that."""
    row: Any = await context.tx.one(
        "with came as (select b.customer_id as id, min(b.finished_at) as first from billing.bills b"  # noqa: S608
        f"  where {COUNTED} and b.customer_id is not null group by 1)"
        " select count(*) as known, count(*) filter (where exists (select from billing.bills e where e.customer_id = came.id"
        f"  and e.state in {SOLD} and e.finished_at < came.first)) as again from came",
        **period.values,
    )
    return row.known, row.again


async def bills_by_hour(context: Context, period: Period, zone: str) -> dict[int, int]:
    """How many bills were finished in each hour of the clock."""
    rows = await context.tx.all(
        "select extract(hour from b.finished_at at time zone :zone)::integer as hour, count(*) as bills from billing.bills b"  # noqa: S608
        f" where {COUNTED} group by 1",
        **period.values, zone=zone,
    )  # fmt: skip
    return {row.hour: row.bills for row in rows}


async def by_kind(context: Context, period: Period) -> Sequence[Row[Any]]:
    """`kind`, such as takeaway, with `bills` and `total`, the most first."""
    return await context.tx.all(
        "select s.kind, coalesce(c.bills, 0) as bills, s.total from (select b.kind, sum(e.total)::bigint as total"  # noqa: S608
        f"  from billing.sales_entries e join billing.bills b on b.id = e.bill_id where {_WITHIN} group by 1) s"
        f" left join (select b.kind, count(*) as bills from billing.bills b where {COUNTED} group by 1) c on c.kind = s.kind order by 3 desc, 1",
        **period.values,
    )


async def dishes(context: Context, period: Period, most: int | None = None) -> Sequence[Row[Any]]:
    """What sold, before discounts, the highest sales first: `name`, `category`, `food`, `quantity` and `amount`."""
    return await context.tx.all(
        "select l.name, max(c.name) as category, max(d.food) as food, (sum(l.quantity) / 1000)::bigint as quantity, sum(l.amount)::bigint as amount"  # noqa: S608
        " from billing.bills b join billing.bill_lines l on l.bill_id = b.id"
        " join menu.dishes d on d.id = l.dish_id join menu.categories c on c.id = d.category_id"
        f" where {COUNTED} group by 1 order by 5 desc, 1 limit :most",
        **period.values, most=most,
    )  # fmt: skip


async def together(context: Context, period: Period) -> Sequence[Row[Any]]:
    """Dishes that were on the same bill: `dish`, `other`, `both` bills with the two, and the bills `with_dish` and `with_other`."""
    return await context.tx.all(
        "with sold as (select distinct l.bill_id, l.dish_id from billing.bill_lines l join billing.bills b on b.id = l.bill_id"  # noqa: S608
        f"  where {COUNTED}),"
        " alone as (select dish_id, count(*) as bills from sold group by 1)"
        " select p.*, a.bills as with_dish, o.bills as with_other from (select one.dish_id as dish, two.dish_id as other, count(*) as both"
        "  from sold one join sold two on two.bill_id = one.bill_id and two.dish_id <> one.dish_id group by 1, 2) p"
        " join alone a on a.dish_id = p.dish join alone o on o.dish_id = p.other",
        **period.values,
    )


async def of_customers(context: Context, period: Period, customers: Sequence[UUID]) -> dict[date, int]:
    """What these customers spent on each day."""
    rows = await context.tx.all(
        "select b.business_day as day, sum(b.total)::bigint as total from billing.bills b"  # noqa: S608
        f" where {COUNTED} and b.customer_id = any(:customers) group by 1",
        **period.values, customers=list(customers),
    )  # fmt: skip
    return {row.day: row.total for row in rows}


async def on_days(context: Context, period: Period, zone: str, hours: tuple[int, int]) -> dict[date, tuple[int, int]]:
    """Bills and sales of guests at tables, for each day, between two hours of the clock."""
    rows = await context.tx.all(
        "select b.business_day as day, count(*) as bills, sum(b.total)::bigint as total from billing.bills b"  # noqa: S608
        f" where {COUNTED} and b.kind = 'dine-in' and extract(hour from b.finished_at at time zone :zone) >= :from"
        " and extract(hour from b.finished_at at time zone :zone) < :to group by 1",
        **period.values, **{"zone": zone, "from": hours[0], "to": hours[1]},
    )  # fmt: skip
    return {row.day: (row.bills, row.total) for row in rows}


async def of_captain(context: Context, person: UUID, day: date) -> int:
    amount: int = await context.tx.value(
        "select coalesce(sum(e.total), 0)::bigint from billing.sales_entries e join billing.bills b on b.id = e.bill_id"
        " join orders.orders o on o.id = b.order_id where o.captain_id = :person and e.day = :day",
        person=person, day=day,
    )  # fmt: skip
    return amount


async def voids_on(context: Context, outlet: UUID, day: date) -> tuple[int, int]:
    """Printed bills that were cancelled without a new one, and bills that were voided after they were paid."""
    row = await context.tx.one(
        "select count(*) as bills, coalesce(sum(total), 0)::bigint as total from ("
        " select total from billing.bills where outlet_id = :outlet and business_day = :day and state = 'cancelled'"
        " union all select total from billing.credit_notes where outlet_id = :outlet and business_day = :day and kind = 'void') v",
        outlet=outlet, day=day,
    )  # fmt: skip
    return (row.bills, row.total) if row else (0, 0)


async def refunds_on(context: Context, outlet: UUID, day: date) -> tuple[int, int]:
    """Money that was given back on bills, not counting whole bills that were voided."""
    row = await context.tx.one(
        "select count(distinct bill_id) as bills, coalesce(sum(total), 0)::bigint as total from billing.credit_notes"
        " where outlet_id = :outlet and business_day = :day and kind = 'refund'",
        outlet=outlet, day=day,
    )  # fmt: skip
    return (row.bills, row.total) if row else (0, 0)


async def unpaid_on(context: Context, outlet: UUID, day: date) -> Sequence[Row[Any]]:
    return await context.tx.all(
        f"select b.order_id, b.total from billing.bills b where {COUNTED} and b.state = 'unpaid'",  # noqa: S608
        **Period([outlet], day, day).values,
    )


async def came_later(context: Context, outlet: UUID, day: date, closed_at: datetime) -> Sequence[Row[Any]]:
    """Bills of a day that arrived after it was closed, such as from a till without internet. Some were printed before, and paid after."""
    return await context.tx.all(
        "select n.short, b.finished_at as at, b.total, coalesce(d.name, '') as till from billing.bills b"  # noqa: S608
        " join billing.bill_numbers n on n.id = b.number_id join billing.number_series s on s.id = n.series_id"
        " left join identity.devices d on d.id = s.device_id"
        f" where b.outlet_id = :outlet and b.business_day = :day and b.state in {SOLD}"
        " and (b.saved_at > :closed or exists (select from core.checks c where c.kind = 'late' and c.subject_id = b.id))"
        " order by b.finished_at",
        outlet=outlet, day=day, closed=closed_at,
    )  # fmt: skip


# ---------- for the reports
@dataclass(frozen=True)
class Mode:
    mode: str
    bills: int
    amount: int


async def by_mode(context: Context, period: Period) -> list[Mode]:
    """How the bills of the period were paid, less what went back in it. Ways that nobody used are left out."""
    rows = await context.tx.all(
        "select mode, sum(bills)::bigint as bills, sum(amount)::bigint as amount from ("  # noqa: S608
        f" select p.method as mode, count(distinct b.id) filter (where {COUNTED}) as bills, sum(p.amount - p.extra) as amount"
        "  from billing.bills b join payments.payments p on p.order_id = b.order_id"
        f" where b.outlet_id = any(:outlets) and b.business_day between :first and :last and b.state in {SOLD}"
        "  and coalesce(b.finished_at < cast(:until as timestamptz), true) group by 1"
        " union all select r.method, 0, -sum(r.amount) from payments.refunds r join billing.credit_notes c on c.id = r.credit_note_id"
        "  where c.outlet_id = any(:outlets) and c.business_day between :first and :last"
        "  and coalesce(c.issued_at < cast(:until as timestamptz), true) group by 1"
        ") m group by 1 having sum(bills) > 0 or sum(amount) <> 0",
        **period.values,
    )
    found = {row.mode: Mode(row.mode, row.bills, row.amount) for row in rows}
    return [found[mode] for mode in ("upi", "cash", "card", "online", "later") if mode in found]


async def by_category(context: Context, period: Period) -> list[tuple[str, int]]:
    """Sales with GST, the most first. Each bill is shared out by what its dishes cost, so this adds up to all sales."""
    rows = await context.tx.all(
        "select c.name, round(sum(e.total::numeric * l.amount / b.subtotal))::bigint as amount from billing.sales_entries e"  # noqa: S608
        " join billing.bills b on b.id = e.bill_id join billing.bill_lines l on l.bill_id = b.id"
        " join menu.dishes d on d.id = l.dish_id join menu.categories c on c.id = d.category_id"
        f" where {_WITHIN} and b.subtotal > 0 group by 1 order by 2 desc, 1",
        **period.values,
    )
    found = [(row.name, row.amount) for row in rows]
    if not found:
        return []
    # What rounding left over goes to the biggest one.
    total = sum(row.total for row in (await sales(context, period)).values())
    (name, amount), *others = found
    return [(name, amount + total - sum(each for _, each in found)), *others]


async def by_person(context: Context, period: Period, role: Literal["captain", "biller"]) -> Sequence[Row[Any]]:
    """`id`, `name`, `title`, `bills`, `sales`, `discounts`, and of captains the `minutes` until the first order."""
    who = "o.captain_id" if role == "captain" else "b.finished_by"
    minutes = (
        "(select avg(extract(epoch from (select min(k.sent_at) from kitchen.kot_orders ko join kitchen.kots k on k.id = ko.kot_id"  # noqa: S608
        "  where ko.order_id = o.id) - o.opened_at) / 60) from orders.orders o join billing.bills b on b.order_id = o.id"
        f"  where o.captain_id = p.id and o.kind = 'dine-in' and {COUNTED})"
        if role == "captain"
        else "null"
    )
    return await context.tx.all(
        "select p.id, p.name, p.title, s.sales, s.discounts, coalesce(c.bills, 0) as bills,"  # noqa: S608
        f" round({minutes})::integer as minutes"
        f" from (select {who} as person, sum(e.total)::bigint as sales, sum(e.discounts)::bigint as discounts from billing.sales_entries e"
        f"  join billing.bills b on b.id = e.bill_id join orders.orders o on o.id = b.order_id where {_WITHIN} group by 1) s"
        f" left join (select {who} as person, count(*) as bills from billing.bills b join orders.orders o on o.id = b.order_id"
        f"  where {COUNTED} group by 1) c on c.person = s.person join identity.people p on p.id = s.person"
        " order by p.name",
        **period.values,
    )


async def given_away(context: Context, period: Period) -> Sequence[Row[Any]]:
    """Discounts, refunds, voids and cancelled printed bills, the newest first."""
    return await context.tx.all(
        "select g.*, n.short as number, p.name as by, a.name as approved_by from ("  # noqa: S608
        " select c.kind as what, null::integer as percent, c.issued_at as at, c.business_day as day, b.order_id as sale, b.number_id,"
        "  c.reason, c.person_id, c.approval_id, c.total as amount"
        "  from billing.credit_notes c join billing.bills b on b.id = c.bill_id"
        "  where c.outlet_id = any(:outlets) and c.business_day between :first and :last"
        " union all select 'discount', round(d.amount * 100.0 / nullif(b.subtotal, 0))::integer, b.finished_at, b.business_day, b.order_id,"
        "  b.number_id, d.reason, d.person_id, d.approval_id, d.amount"
        "  from billing.bills b join billing.bill_adjustments d on d.bill_id = b.id and d.kind = 'discount'"
        f"  where {COUNTED} and d.amount > 0"
        " union all select 'cancelled', null, b.finished_at, b.business_day, b.order_id, b.number_id, coalesce(b.finish_reason, ''),"
        "  b.finished_by, b.approval_id, b.total from billing.bills b"
        "  where b.outlet_id = any(:outlets) and b.business_day between :first and :last and b.state = 'cancelled'"
        ") g join billing.bill_numbers n on n.id = g.number_id left join identity.people p on p.id = g.person_id"
        " left join identity.approvals v on v.id = g.approval_id left join identity.people a on a.id = v.approver_id"
        " order by g.at desc",
        **period.values,
    )


async def sold_since(context: Context, period: Period, since: Mapping[UUID, datetime]) -> dict[tuple[UUID, date], int]:
    """What these dishes brought in, before GST and after discounts, by outlet and day. Each counts from its own moment on."""
    rows = await context.tx.all(
        "select e.outlet_id as outlet, e.day, round(sum(e.taxable::numeric * l.amount / b.subtotal))::bigint as amount"  # noqa: S608
        " from unnest(cast(:dishes as uuid[]), cast(:since as timestamptz[])) as r(dish, since) join billing.bill_lines l on l.dish_id = r.dish"
        " join billing.bills b on b.id = l.bill_id and b.finished_at >= r.since join billing.sales_entries e on e.bill_id = b.id"
        f" where {_WITHIN} and b.subtotal > 0 group by 1, 2",
        **period.values, dishes=list(since), since=list(since.values()),
    )  # fmt: skip
    return {(row.outlet, row.day): row.amount for row in rows}


async def has_any(context: Context, outlets: Sequence[UUID], until: date = date.max) -> bool:
    """Whether a bill was ever finished there, or up to a day."""
    return bool(
        await context.tx.value(
            f"select exists (select from billing.bills where outlet_id = any(:outlets) and state in {SOLD} and business_day <= :until)",  # noqa: S608
            outlets=list(outlets),
            until=until,
        )
    )


async def rates(context: Context, period: Period) -> list[int]:
    """The GST rates of what was sold, in hundredths of a percent."""
    rows = await context.tx.all(
        "select distinct 2 * x.rate as rate from billing.bills b join billing.bill_taxes x on x.bill_id = b.id and x.kind = 'cgst'"  # noqa: S608
        f" where {COUNTED} order by 1",
        **period.values,
    )
    return [row.rate for row in rows]
