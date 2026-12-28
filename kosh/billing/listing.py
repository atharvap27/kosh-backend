"""The bills behind the sales figures: the list in the Back office, and the lines of an export."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Row

from kosh.billing.figures import SOLD
from kosh.core.context import Context

MOST_SHOWN = 500


@dataclass(frozen=True)
class Filter:
    first: date
    last: date
    search: str = ""
    kind: str | None = None
    mode: str | None = None
    # Whoever served the table or took the money.
    staff: str | None = None
    status: Literal["paid", "refund", "void"] | None = None


# Bills that were finished on these days, and older ones that got a credit note on them. `kept` is what each brought in then.
_SALES = f"""
  with notes as (
    select bill_id, sum(total)::bigint as total, bool_or(kind = 'void') as is_void,
      sum(total) filter (where business_day between :first and :last)::bigint as in_range,
      coalesce(bool_or(kind = 'void' and business_day <= :last), false) as void_by_end
    from billing.credit_notes where outlet_id = :outlet group by 1
  ), sales as (
    select b.order_id as id, n.short as number, b.place, b.kind, b.business_day as day, b.finished_at as at, b.total,
      b.state = 'unpaid' as unpaid, c.name as customer, c.mobile, t.name as table_name, w.name as captain, p.name as paid_by,
      coalesce(r.total, 0) as refunded,
      case when r.is_void then 'void' when r.total >= b.total then 'refunded' when r.total > 0 then 'part-refund' else 'paid' end as status,
      array(select method from payments.payments m where m.order_id = b.order_id and m.amount > m.extra group by 1 order by min(m.at)) as modes,
      case when b.business_day between :first and :last then b.total else 0 end - coalesce(r.in_range, 0) as kept,
      b.business_day between :first and :last and not coalesce(r.void_by_end, false) as counts
    from billing.bills b join billing.bill_numbers n on n.id = b.number_id join orders.orders o on o.id = b.order_id
      left join notes r on r.bill_id = b.id left join customers.customers c on c.id = b.customer_id
      left join floor.tables t on t.id = o.table_id
      left join identity.people w on w.id = o.captain_id left join identity.people p on p.id = b.finished_by
    where b.outlet_id = :outlet and b.state in {SOLD} and (b.business_day between :first and :last or r.in_range > 0)
  )
"""  # noqa: S608
_MATCHES = """
  (:search = '' or starts_with(lower(number), :digits) or starts_with(ltrim(lower(number), 'abcdefghijklmnopqrstuvwxyz'), :digits)
    or strpos(lower(place), :search) > 0 or lower(table_name) = :search or strpos(lower(customer), :search) > 0
    or (length(:digits) > 3 and strpos(mobile, :digits) > 0))
  and (cast(:kind as text) is null or kind = :kind) and (cast(:mode as text) is null or :mode = any(modes))
  and (cast(:staff as text) is null or :staff in (captain, paid_by))
  and (cast(:status as text) is null or status = :status or (:status = 'refund' and status in ('refunded', 'part-refund')))
"""


async def find(context: Context, outlet: UUID, wanted: Filter) -> tuple[Sequence[Row[Any]], Row[Any]]:
    """The newest bills that match, and about all that match: `bills`, `amount`, `found`, and the `staff` of these days."""
    search = wanted.search.strip().lower()
    values = {**vars(wanted), "outlet": outlet, "search": search, "digits": "".join(search.split())}
    rows = await context.tx.all(
        f"{_SALES} select * from sales where {_MATCHES} order by at desc limit {MOST_SHOWN}",  # noqa: S608
        **values,
    )
    about = await context.tx.one(
        f"{_SALES} select count(*) filter (where counts) as bills, coalesce(sum(kept), 0)::bigint as amount, count(*) as found,"  # noqa: S608
        " array(select distinct s.who from sales, lateral (values (captain), (paid_by)) as s(who) where s.who is not null order by 1) as staff"
        f" from sales where {_MATCHES}",
        **values,
    )
    if about is None:
        raise RuntimeError("Counting always gives a row")
    return rows, about


async def to_export(context: Context, outlet: UUID, first: date, last: date) -> Sequence[Row[Any]]:
    """Every bill of these days with its GST, oldest first."""
    return await context.tx.all(
        f"{_SALES} select s.*, b.taxable, b.cgst, b.sgst, b.round_off,"  # noqa: S608
        " array(select distinct x.rate from billing.bill_taxes x where x.bill_id = b.id and x.kind = 'cgst') as rates,"
        " (select coalesce(json_agg(json_build_array(l.name, l.quantity / 1000, l.unit_price) order by l.position), '[]')"
        "   from billing.bill_lines l where l.bill_id = b.id) as dishes"
        " from sales s join billing.bills b on b.order_id = s.id and b.state in ('paid', 'on-account', 'unpaid')"
        " where s.day between :first and :last order by s.at",
        outlet=outlet, first=first, last=last,
    )  # fmt: skip


async def credit_notes(context: Context, outlet: UUID, first: date, last: date) -> Sequence[Row[Any]]:
    """What was given back on these days, oldest first."""
    return await context.tx.all(
        "select c.short, c.business_day as day, c.issued_at as at, c.kind, c.reason, c.total, n.short as bill, p.name as by"
        " from billing.credit_notes c join billing.bills b on b.id = c.bill_id join billing.bill_numbers n on n.id = b.number_id"
        " join identity.people p on p.id = c.person_id"
        " where c.outlet_id = :outlet and c.business_day between :first and :last order by c.issued_at",
        outlet=outlet, first=first, last=last,
    )  # fmt: skip
