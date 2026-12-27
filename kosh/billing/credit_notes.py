"""Credit notes: money that is given back on a bill, or a whole bill that was a mistake. The bill itself never changes."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.billing import Series, take_number
from kosh.billing.sums import divided
from kosh.core.context import Context
from kosh.core.problems import refused

type Kind = Literal["refund", "void"]


@dataclass(frozen=True)
class Chosen:
    """How much of one line of the bill is given back."""

    position: int
    quantity: int


@dataclass(frozen=True)
class CreditNote:
    id: UUID
    short: str
    total: int


async def lock_bill(context: Context, order_id: UUID) -> Row[Any]:
    """The finished bill of an order. Two people who refund it at the same moment wait for each other."""
    bill = await context.tx.one(
        "select b.* from billing.bills b join billing.bill_numbers n on n.id = b.number_id"
        " where b.order_id = :order and n.state = 'used' and b.state in ('paid', 'on-account', 'unpaid') for update of b",
        order=order_id,
    )
    if bill is None:
        raise refused("Only a finished bill can be refunded.")
    return bill


async def given_back(context: Context, bill: UUID) -> int:
    amount: int = await context.tx.value(
        "select coalesce(sum(total), 0)::bigint from billing.credit_notes where bill_id = :bill", bill=bill
    )
    return amount


async def worth(context: Context, bill: Row[Any], chosen: Sequence[Chosen]) -> int:
    """What these dishes cost with GST, in whole rupees. A discount on the bill also made them cheaper.
    The app's `refundFor` works out the same."""
    lines = {
        row.position: row
        for row in await context.tx.all(
            "select l.position, l.quantity / 1000 as quantity, l.unit_price, (select coalesce(sum(c.quantity), 0) / 1000"
            " from billing.credit_note_lines c where c.bill_id = l.bill_id and c.position = l.position) as gone"
            " from billing.bill_lines l where l.bill_id = :bill",
            bill=bill.id,
        )
    }
    amount = 0
    for each in chosen:
        line = lines.get(each.position)
        if line is None or not 0 < each.quantity <= line.quantity - line.gone:
            raise refused("This dish was given back already. Look at the bill again.")
        amount += each.quantity * line.unit_price
    if not bill.subtotal:
        return 0
    with_tax = bill.taxable + bill.cgst + bill.sgst
    return divided(amount * with_tax, bill.subtotal * 100) * 100


async def issue(
    context: Context,
    bill: Row[Any],
    kind: Kind,
    amount: int,
    chosen: Sequence[Chosen],
    *,
    series: Series,
    issued_on: date,
    day: date,
    reason: str,
    approval: UUID | None = None,
    at: datetime | None = None,
) -> CreditNote:
    """Takes `amount` off the bill, now or `at`, with its share of each tax. All credit notes of a bill together never take more tax than it had."""
    before = await given_back(context, bill.id)
    if not 0 < amount <= bill.total - before:
        raise refused("This is more than what is left of the bill.")
    after = before + amount

    def share(whole: int) -> int:
        """The part of this credit note. Counting from the start each time, no paisa is lost."""
        return divided(whole * after, bill.total) - divided(whole * before, bill.total)

    cgst, sgst, round_off = share(bill.cgst), share(bill.sgst), share(bill.round_off)
    note, taken = uuid7(), await take_number(context, series, "credit-note")
    await context.tx.run(
        "insert into billing.credit_notes (id, restaurant_id, outlet_id, bill_id, kind, series_id, number, text, short, issued_at, issued_on,"
        " business_day, reason, person_id, approval_id, taxable, cgst, sgst, round_off, total)"
        " values (:id, :restaurant, :outlet, :bill, :kind, :series, :number, :text, :short, coalesce(cast(:at as timestamptz), now()), :issued_on,"
        " :day, :reason, :person, :approval, :taxable, :cgst, :sgst, :round_off, :total)",
        id=note, restaurant=context.restaurant_id, outlet=bill.outlet_id, bill=bill.id, kind=kind, **taken, issued_on=issued_on, at=at,
        day=day, reason=reason, person=context.person_id, approval=approval, cgst=cgst, sgst=sgst, round_off=round_off,
        taxable=amount - cgst - sgst - round_off, total=amount,
    )  # fmt: skip
    await context.tx.run_each(
        "insert into billing.credit_note_lines (credit_note_id, restaurant_id, bill_id, position, quantity)"
        " values (:note, :restaurant, :bill, :position, :quantity * 1000)",
        [{**vars(each), "note": note, "restaurant": context.restaurant_id, "bill": bill.id} for each in chosen],
    )
    await _add_taxes(context, bill, note, share, cgst, sgst)
    return CreditNote(note, taken["short"], amount)


async def _add_taxes(
    context: Context, bill: Row[Any], note: UUID, share: Callable[[int], int], cgst: int, sgst: int
) -> None:
    """Each rate gets its share. What rounding leaves over goes to the last one, so that the rates add up to the credit note."""
    taxes = await context.tx.all(
        "select kind, rate, taxable, amount from billing.bill_taxes where bill_id = :bill order by kind, rate",
        bill=bill.id,
    )
    rows = []
    for kind, whole in (("cgst", cgst), ("sgst", sgst)):
        own, left = [tax for tax in taxes if tax.kind == kind], whole
        for tax in own:
            amount = left if tax is own[-1] else share(tax.amount)
            left -= amount
            rows.append({"kind": kind, "rate": tax.rate, "taxable": share(tax.taxable), "amount": amount})
    await context.tx.run_each(
        "insert into billing.credit_note_taxes (credit_note_id, restaurant_id, kind, rate, taxable, amount)"
        " values (:note, :restaurant, :kind, :rate, :taxable, :amount)",
        [{**row, "note": note, "restaurant": context.restaurant_id} for row in rows],
    )


async def of_bills(context: Context, bills: Sequence[UUID]) -> dict[UUID, list[Row[Any]]]:
    """The credit notes of each bill, oldest first, with who made them."""
    notes: dict[UUID, list[Row[Any]]] = {bill: [] for bill in bills}
    for row in await context.tx.all(
        "select c.id, c.bill_id, c.kind, c.short, c.reason, c.total, c.business_day, c.issued_at, p.name as by"
        " from billing.credit_notes c join identity.people p on p.id = c.person_id where c.bill_id = any(:bills) order by c.issued_at, c.id",
        bills=list(bills),
    ):
        notes[row.bill_id].append(row)
    return notes


async def lines_back(context: Context, bill: UUID) -> dict[int, int]:
    """How many of each line of the bill were given back, by position."""
    rows = await context.tx.all(
        "select position, sum(quantity) / 1000 as quantity from billing.credit_note_lines where bill_id = :bill group by 1",
        bill=bill,
    )
    return {row.position: row.quantity for row in rows}
