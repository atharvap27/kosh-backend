"""What the GST portal wants to know. Bills and credit notes count by the date on the paper, not by the business day."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import Row

from kosh.billing import RESTAURANT_SERVICE
from kosh.billing.figures import SOLD
from kosh.core.context import Context

FORMAT = re.compile(r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
LETTERS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def is_gstin(text: str) -> bool:
    """The last letter checks the others, so one typing mistake is always found."""
    if not FORMAT.fullmatch(text):
        return False
    total = 0
    for index, letter in enumerate(text[:14]):
        product = LETTERS.index(letter) * (1 + index % 2)
        total += product // 36 + product % 36
    return LETTERS[-total % 36] == text[14]


@dataclass(frozen=True)
class Dates:
    outlets: Sequence[UUID]
    first: date
    last: date

    @property
    def values(self) -> dict[str, object]:
        return {"outlets": list(self.outlets), "first": self.first, "last": self.last}


# Each bill and each credit note, and what they say for each rate. The rate is that of CGST and SGST together, and 0 for
# dishes without GST. Credit notes are less than nothing.
_PAPERS = f"""
  with papers as (
    select b.id as bill_id, null::uuid as note_id, b.outlet_id, b.seller_gstin, coalesce(k.gstin, b.buyer_gstin) as buyer_gstin,
      n.text as number, b.issued_on, b.taxable, b.total, 1 as sign, 'bill' as kind
    from billing.bills b join billing.bill_numbers n on n.id = b.number_id left join billing.gstin_corrections k on k.bill_id = b.id
    where b.outlet_id = any(:outlets) and b.issued_on between :first and :last and b.state in {SOLD}
    union all
    select b.id, c.id, b.outlet_id, b.seller_gstin, coalesce(k.gstin, b.buyer_gstin), c.text, c.issued_on, c.taxable, c.total, -1, c.kind
    from billing.credit_notes c join billing.bills b on b.id = c.bill_id left join billing.gstin_corrections k on k.bill_id = b.id
    where c.outlet_id = any(:outlets) and c.issued_on between :first and :last
  ), taxed as (
    select p.bill_id, p.note_id, 2 * x.rate as rate, max(x.taxable) as taxable,
      sum(x.amount) filter (where x.kind = 'cgst') as cgst, sum(x.amount) filter (where x.kind = 'sgst') as sgst
    from papers p join (
      select bill_id, null::uuid as note_id, kind, rate, taxable, amount from billing.bill_taxes
      union all select n.bill_id, n.id, t.kind, t.rate, t.taxable, t.amount
        from billing.credit_note_taxes t join billing.credit_notes n on n.id = t.credit_note_id
    ) x on x.bill_id = p.bill_id and x.note_id is not distinct from p.note_id
    group by 1, 2, 3
  ), parts as (
    select p.*, t.rate, p.sign * t.taxable as part, p.sign * t.cgst as cgst, p.sign * t.sgst as sgst
    from papers p join taxed t on t.bill_id = p.bill_id and t.note_id is not distinct from p.note_id
    union all
    select p.*, 0, p.sign * (p.taxable - coalesce(t.taxable, 0)), 0, 0
    from papers p left join (select bill_id, note_id, sum(taxable) as taxable from taxed group by 1, 2) t
      on t.bill_id = p.bill_id and t.note_id is not distinct from p.note_id
    where p.taxable <> coalesce(t.taxable, 0)
  )
"""  # noqa: S608


async def by_outlet(context: Context, dates: Dates) -> Sequence[Row[Any]]:
    """`outlet`, `bills`, `taxable`, `cgst`, `sgst`, `total`, the `rates`, `voids`, and the credit notes with their taxable value."""
    return await context.tx.all(
        f"{_PAPERS} select p.outlet_id as outlet, count(*) filter (where kind = 'bill') - count(*) filter (where kind = 'void') as bills,"  # noqa: S608
        " sum(sign * taxable)::bigint as taxable, sum(sign * total)::bigint as total,"
        " count(*) filter (where kind = 'void') as voids, count(*) filter (where sign < 0) as notes,"
        " coalesce(sum(taxable) filter (where sign < 0), 0)::bigint as given_back,"
        " count(*) filter (where kind = 'bill' and buyer_gstin <> '') as company_bills,"
        " coalesce(sum(sign * taxable) filter (where buyer_gstin <> ''), 0)::bigint as company_taxable,"
        " (select coalesce(sum(x.cgst), 0)::bigint from parts x where x.outlet_id = p.outlet_id) as cgst,"
        " (select coalesce(sum(x.sgst), 0)::bigint from parts x where x.outlet_id = p.outlet_id) as sgst,"
        " array(select distinct x.rate from parts x where x.outlet_id = p.outlet_id and x.rate > 0 order by 1) as rates"
        " from papers p group by p.outlet_id",
        **dates.values,
    )


async def for_companies(context: Context, dates: Dates) -> Sequence[Row[Any]]:
    """Every rate of every bill and credit note that has the GSTIN of a company on it."""
    return await context.tx.all(
        f"{_PAPERS} select seller_gstin, buyer_gstin, note_id, number, issued_on, total, rate, sign * part as taxable,"  # noqa: S608
        " sign * cgst as cgst, sign * sgst as sgst from parts where buyer_gstin <> '' and rate > 0 order by issued_on, number, rate",
        **dates.values,
    )


async def for_others(context: Context, dates: Dates) -> Sequence[Row[Any]]:
    """All other bills for each rate, less what was given back. Rate 0 has the dishes without GST."""
    return await context.tx.all(
        f"{_PAPERS} select seller_gstin, buyer_gstin <> '' as to_company, rate, sum(part)::bigint as taxable, sum(cgst)::bigint as cgst,"  # noqa: S608
        " sum(sgst)::bigint as sgst from parts where rate = 0 or buyer_gstin = '' group by 1, 2, 3 order by 3",
        **dates.values,
    )


async def by_code(context: Context, dates: Dates) -> Sequence[Row[Any]]:
    """For each product code and rate. A part of a bill is shared out by what its dishes cost; the service charge has no dish."""
    return await context.tx.all(
        f"{_PAPERS}, shared as ("  # noqa: S608
        " select p.seller_gstin, p.buyer_gstin <> '' as to_company, coalesce(nullif(l.hsn, ''), :service) as code, p.rate, l.quantity, p.sign,"
        "  coalesce(l.amount::numeric / nullif(sum(l.amount) over (partition by p.bill_id, p.note_id, p.rate), 0), 1) as share,"
        "  p.part, p.cgst, p.sgst"
        " from parts p left join billing.bill_lines l on l.bill_id = p.bill_id and l.gst_rate = p.rate)"
        " select seller_gstin, to_company, code, rate, sum(case when sign > 0 then quantity else 0 end)::bigint as quantity,"
        " round(sum(part * share))::bigint as taxable, round(sum(cgst * share))::bigint as cgst, round(sum(sgst * share))::bigint as sgst"
        " from shared group by 1, 2, 3, 4 order by 1, 2, 3, 4",
        service=RESTAURANT_SERVICE, **dates.values,
    )  # fmt: skip


async def numbers_used(context: Context, dates: Dates) -> Sequence[Row[Any]]:
    """The first and last number of each series, how many there are, and how many were cancelled."""
    return await context.tx.all(
        "select g.gstin as seller_gstin, s.kind, (array_agg(d.text order by d.number))[1] as first, (array_agg(d.text order by d.number desc))[1] as last,"
        " count(*) as count, count(*) filter (where d.cancelled) as cancelled from ("
        "  select n.series_id, n.number, n.text, n.state = 'cancelled' as cancelled, coalesce(b.issued_on, (n.given_at at time zone o.time_zone)::date) as day"
        "   from billing.bill_numbers n join restaurants.outlets o on o.id = n.outlet_id left join billing.bills b on b.number_id = n.id"
        "   where n.outlet_id = any(:outlets) and n.state <> 'given'"
        "  union all select series_id, number, text, false, issued_on from billing.credit_notes where outlet_id = any(:outlets)"
        " ) d join billing.number_series s on s.id = d.series_id join restaurants.outlets o on o.id = s.outlet_id"
        " join restaurants.gst_registrations g on g.id = o.gst_registration_id"
        " where d.day between :first and :last group by g.gstin, s.id, s.kind order by g.gstin, s.kind, 3",
        **dates.values,
    )


async def missing_numbers(context: Context, outlets: Sequence[UUID]) -> int:
    """Kosh gives numbers one after the other, so this is always 0 unless something is badly wrong."""
    missing: int = await context.tx.value(
        "select coalesce(sum(s.last_number - (select count(*) from billing.bill_numbers n where n.series_id = s.id)), 0)::bigint"
        " from billing.number_series s where s.kind = 'bill' and s.outlet_id = any(:outlets)",
        outlets=list(outlets),
    )
    return missing


async def wrong_gstins(context: Context, dates: Dates) -> list[Row[Any]]:
    """Bills for companies whose GSTIN cannot be right."""
    rows = await context.tx.all(
        "select b.id, b.order_id, n.short, b.business_day as day, b.total, coalesce(k.gstin, b.buyer_gstin) as gstin"  # noqa: S608
        " from billing.bills b join billing.bill_numbers n on n.id = b.number_id left join billing.gstin_corrections k on k.bill_id = b.id"
        f" where b.outlet_id = any(:outlets) and b.issued_on between :first and :last and b.state in {SOLD} and b.buyer_gstin <> ''"
        " order by b.issued_at",
        **dates.values,
    )
    return [row for row in rows if not is_gstin(row.gstin)]


async def correct_gstin(context: Context, bill: UUID, gstin: str) -> None:
    """The bill stays as it was printed. The GST file takes the right one."""
    await context.tx.run(
        "insert into billing.gstin_corrections (bill_id, restaurant_id, gstin, person_id) values (:bill, :restaurant, :gstin, :person)"
        " on conflict (bill_id) do update set gstin = excluded.gstin, person_id = excluded.person_id, at = now()",
        bill=bill, restaurant=context.restaurant_id, gstin=gstin, person=context.person_id,
    )  # fmt: skip
