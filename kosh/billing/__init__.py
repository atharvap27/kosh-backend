"""Bills, the legal paper, and their numbers. A bill never changes: when its order changes, a new one takes its place."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.billing.sums import Totals
from kosh.core.context import Context

# I and O look like numbers, and S is the server's.
LETTERS = "ABCDEFGHJKLMNPQRTUVWXYZ"
SERVER_LETTER = "S"
RESTAURANT_SERVICE = "996331"
MOST_PREFIX = 9
type FinalState = Literal["paid", "on-account", "unpaid"]


@dataclass(frozen=True)
class Series:
    """Whose numbers to use: those of a till, or without a till those of the server."""

    outlet: UUID
    till: UUID | None
    prefix: str
    year: str


@dataclass(frozen=True)
class Number:
    id: UUID
    short: str


def financial_year(day: date) -> str:
    """It starts on 1 April: "26-27"."""
    first = day.year if day.month >= 4 else day.year - 1
    return f"{first % 100:02d}-{(first + 1) % 100:02d}"


def prefix_in(prefix: str, year: str) -> str:
    """The year inside a prefix such as "KP/26-27/" moves on by itself."""
    return re.sub(r"\d\d-\d\d", year, prefix)[:MOST_PREFIX]


# ---------- numbers
async def give_number(context: Context, series: Series, order_id: UUID) -> Number:
    row = await _locked_series(context, series)
    number, short = row.last_number + 1, f"{row.letter}{row.last_number + 1}"
    await context.tx.run(
        "update billing.number_series set last_number = :number where id = :id", number=number, id=row.id
    )
    given = Number(uuid7(), short)
    await context.tx.run(
        "insert into billing.bill_numbers (id, restaurant_id, outlet_id, series_id, order_id, number, text, short)"
        " values (:id, :restaurant, :outlet, :series, :order, :number, :text, :short)",
        id=given.id, restaurant=context.restaurant_id, outlet=series.outlet, series=row.id, order=order_id, number=number,
        text=prefix_in(series.prefix, series.year) + short, short=short,
    )  # fmt: skip
    return given


async def _locked_series(context: Context, series: Series) -> Row[Any]:
    where = "outlet_id = :outlet and kind = 'bill' and financial_year = :year and device_id is not distinct from :till"
    same = {"outlet": series.outlet, "year": series.year, "till": series.till}
    find = f"select id, letter, last_number from billing.number_series where {where} for update"  # noqa: S608
    row = await context.tx.one(find, **same)
    if row is None:
        # Two new tills must not get the same letter.
        await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 5))", id=str(series.outlet))
        await context.tx.run(
            "insert into billing.number_series (id, restaurant_id, outlet_id, device_id, letter, kind, financial_year)"
            " values (:id, :restaurant, :outlet, :till, :letter, 'bill', :year) on conflict do nothing",
            id=uuid7(), restaurant=context.restaurant_id, letter=await _letter(context, series), **same,
        )  # fmt: skip
        row = await context.tx.one(find, **same)
    if row is None:
        raise RuntimeError("The series was just made")
    return row


async def _letter(context: Context, series: Series) -> str:
    """A till keeps its letter from year to year. No other till at this outlet ever gets it."""
    if series.till is None:
        return SERVER_LETTER
    rows = await context.tx.all(
        "select distinct letter, device_id from billing.number_series where outlet_id = :outlet", outlet=series.outlet
    )
    own = next((row.letter for row in rows if row.device_id == series.till), None)
    if own:
        return str(own)
    taken = {row.letter for row in rows}
    free = [*LETTERS, *(first + second for first in LETTERS for second in LETTERS)]
    return next(letter for letter in free if letter not in taken)


async def next_number(context: Context, series: Series) -> str:
    """Only for showing. The number is given when a bill starts."""
    last = await context.tx.value(
        "select last_number from billing.number_series where outlet_id = :outlet and kind = 'bill'"
        " and financial_year = :year and device_id is not distinct from :till",
        outlet=series.outlet, year=series.year, till=series.till,
    )  # fmt: skip
    return f"{await _letter(context, series)}{(last or 0) + 1}"


async def end_number(context: Context, order_id: UUID, reason: str, *, was_used: bool) -> None:
    """The newest unused number is given out again. Any other stays in the list as cancelled, for the GST file."""
    row = await context.tx.one(
        "select n.id, n.number, n.series_id, s.last_number from billing.bill_numbers n"
        " join billing.number_series s on s.id = n.series_id"
        " where n.order_id = :order and n.state = 'given' for update",
        order=order_id,
    )
    if row is None:
        return
    if not was_used and row.number == row.last_number:
        await context.tx.run("delete from billing.bill_numbers where id = :id", id=row.id)
        await context.tx.run(
            "update billing.number_series set last_number = last_number - 1 where id = :id", id=row.series_id
        )
        return
    await context.tx.run(
        "update billing.bill_numbers set state = 'cancelled', ended_at = now(), reason = :reason where id = :id",
        id=row.id, reason=reason,
    )  # fmt: skip


async def number_of(context: Context, order_id: UUID) -> Row[Any] | None:
    return await context.tx.one(
        "select n.id, n.short, n.text, n.state, s.financial_year from billing.bill_numbers n"
        " join billing.number_series s on s.id = n.series_id where n.order_id = :order and n.state <> 'cancelled'",
        order=order_id,
    )


async def numbers_of(context: Context, orders: Sequence[UUID]) -> dict[UUID, str]:
    rows = await context.tx.all(
        "select order_id, short from billing.bill_numbers where order_id = any(:ids) and state <> 'cancelled'",
        ids=list(orders),
    )
    return {row.order_id: row.short for row in rows}


# ---------- bills
CURRENT = "select b.*, n.short, n.text as number from billing.bills b join billing.bill_numbers n on n.id = b.number_id where n.state = 'used'"


async def current_bills(context: Context, orders: Sequence[UUID]) -> dict[UUID, Row[Any]]:
    """The bill of each order that has one now."""
    rows = await context.tx.all(f"{CURRENT} and b.order_id = any(:ids)", ids=list(orders))
    return {row.order_id: row for row in rows}


async def current_bill(context: Context, order_id: UUID) -> Row[Any] | None:
    return (await current_bills(context, [order_id])).get(order_id)


@dataclass(frozen=True)
class BillLine:
    dish_id: UUID
    code: int
    name: str
    name_hindi: str
    details: str
    quantity: int
    unit_price: int
    gst_rate: int
    hsn: str


@dataclass(frozen=True)
class Adjustment:
    kind: str
    amount: int
    reason: str = ""
    person: UUID | None = None
    approval: UUID | None = None


async def issue(
    context: Context,
    order_id: UUID,
    number: UUID,
    issued_on: date,
    header: dict[str, object],
    lines: Sequence[BillLine],
    totals: Totals,
    adjustments: Sequence[Adjustment],
) -> UUID:
    """Makes the bill from its order. `header` holds the seller, the buyer and the place."""
    bill, same = uuid7(), {"restaurant": context.restaurant_id}
    content = header | {
        "id": bill, "restaurant_id": context.restaurant_id, "outlet_id": context.outlet, "order_id": order_id,
        "number_id": number, "state": "printed", "issued_on": issued_on, "subtotal": totals.subtotal,
        "discount": totals.discount, "points": totals.points, "service_charge": totals.service_charge,
        "online_charge": totals.online_charge, "taxable": totals.taxable, "cgst": totals.half_tax,
        "sgst": totals.half_tax, "round_off": totals.round_off, "total": totals.total,
    }  # fmt: skip
    await context.tx.run(
        f"insert into billing.bills ({', '.join(content)}) values ({', '.join(':' + name for name in content)})",  # noqa: S608
        **content,
    )
    await context.tx.run(
        "update billing.bill_numbers set state = 'used', ended_at = now(), new_total = :total where id = :id",
        id=number, total=totals.total,
    )  # fmt: skip
    await context.tx.run_each(
        "insert into billing.bill_lines (bill_id, restaurant_id, position, dish_id, code, name, name_hindi, details, quantity,"
        " unit_price, amount, gst_rate, hsn) values (:bill, :restaurant, :position, :dish_id, :code, :name, :name_hindi,"
        " :details, :quantity * 1000, :unit_price, :amount, :gst_rate, :hsn)",
        [
            {**vars(line), **same, "bill": bill, "position": position, "amount": line.quantity * line.unit_price,
             "hsn": line.hsn or RESTAURANT_SERVICE}
            for position, line in enumerate(lines, 1)
        ],
    )  # fmt: skip
    await context.tx.run_each(
        "insert into billing.bill_taxes (bill_id, restaurant_id, kind, rate, taxable, amount)"
        " values (:bill, :restaurant, :kind, :rate, :taxable, :amount)",
        [
            {**same, "bill": bill, "kind": kind, "rate": part.rate // 2, "taxable": part.taxable, "amount": part.half}
            for part in totals.taxes
            for kind in ("cgst", "sgst")
        ],
    )
    await context.tx.run_each(
        "insert into billing.bill_adjustments (bill_id, restaurant_id, kind, amount, reason, person_id, approval_id)"
        " values (:bill, :restaurant, :kind, :amount, :reason, :person, :approval)",
        [{**vars(each), **same, "bill": bill} for each in adjustments if each.amount],
    )
    await context.tx.run(
        "update billing.bill_replacements set new_bill_id = :bill where order_id = :order and new_bill_id is null",
        bill=bill, order=order_id,
    )  # fmt: skip
    return bill


async def printed(context: Context, bill: UUID) -> bool:
    """Counts a print. True if it was printed before, so the paper must say "Duplicate"."""
    copies = await context.tx.value(
        "update billing.bills set printed_at = coalesce(printed_at, now()), copies = copies + 1 where id = :id returning copies",
        id=bill,
    )
    return bool(copies > 1)


async def finish(
    context: Context, bill: UUID, state: FinalState, day: date, reason: str = "", approval: UUID | None = None
) -> None:
    await context.tx.run(
        "update billing.bills set state = :state, business_day = :day, finished_at = now(), finished_by = :person,"
        " finish_reason = nullif(:reason, ''), approval_id = :approval where id = :id",
        id=bill, state=state, day=day, person=context.person, reason=reason, approval=approval,
    )  # fmt: skip


async def take_back(
    context: Context,
    bill: Row[Any],
    state: Literal["replaced", "cancelled"],
    day: date,
    reason: str,
    approval: UUID | None = None,
) -> None:
    """The paper is out there, so its number stays in the list, with its total."""
    await context.tx.run(
        "update billing.bills set state = :state, business_day = :day, finished_at = now(), finished_by = :person,"
        " finish_reason = :reason, approval_id = :approval where id = :id",
        id=bill.id, state=state, day=day, person=context.person, reason=reason, approval=approval,
    )  # fmt: skip
    await context.tx.run(
        "update billing.bill_numbers set state = 'cancelled', ended_at = now(), reason = :reason, old_total = :old,"
        " new_total = :new, approval_id = :approval where id = :id",
        id=bill.number_id, reason=reason, old=bill.total, new=0 if state == "cancelled" else None, approval=approval,
    )  # fmt: skip


# ---------- what takes the place of a printed bill
async def replaces(context: Context, order_id: UUID, old_bills: Sequence[UUID]) -> None:
    await context.tx.run_each(
        "insert into billing.bill_replacements (restaurant_id, old_bill_id, order_id) values (:restaurant, :bill, :order)"
        " on conflict do nothing",
        [{"restaurant": context.restaurant_id, "bill": bill, "order": order_id} for bill in old_bills],
    )


async def not_yet_replaced(context: Context, order_id: UUID) -> list[UUID]:
    """Printed bills whose place this order takes, while it has no bill of its own yet."""
    rows = await context.tx.all(
        "select old_bill_id from billing.bill_replacements where order_id = :order and new_bill_id is null",
        order=order_id,
    )
    return [row.old_bill_id for row in rows]


@dataclass(frozen=True)
class Replaced:
    """Printed bills, and every order that together takes their place."""

    old_bills: list[UUID]
    old_total: int
    orders: list[UUID]


async def replaced_by(context: Context, order_id: UUID) -> Replaced | None:
    """None if there is no printed bill before this one, or its smaller total was approved already."""
    bills = await not_yet_replaced(context, order_id)
    if not bills:
        return None
    rows = await context.tx.all(
        "with recursive joined as ("
        "   select old_bill_id, order_id from billing.bill_replacements where old_bill_id = any(:bills)"
        "   union select r.old_bill_id, r.order_id from billing.bill_replacements r"
        "     join joined j on r.old_bill_id = j.old_bill_id or (r.order_id = j.order_id and r.new_bill_id is null)"
        " ) select j.order_id, b.id, b.total, n.approval_id from joined j join billing.bills b on b.id = j.old_bill_id"
        " join billing.bill_numbers n on n.id = b.number_id",
        bills=bills,
    )
    old = {row.id: row for row in rows}
    if all(row.approval_id for row in old.values()):
        return None
    return Replaced(list(old), sum(row.total for row in old.values()), sorted({row.order_id for row in rows}))


async def note_new_total(context: Context, old_bills: Sequence[UUID], total: int, approval: UUID | None) -> None:
    await context.tx.run(
        "update billing.bill_numbers set new_total = :total, approval_id = coalesce(approval_id, :approval)"
        " where id in (select number_id from billing.bills where id = any(:bills))",
        total=total, approval=approval, bills=list(old_bills),
    )  # fmt: skip


async def no_new_bill(context: Context, order_id: UUID, approval: UUID | None) -> int:
    """The order ended without a bill. The answer is the total of the printed bills that nothing replaces now."""
    bills = await not_yet_replaced(context, order_id)
    await context.tx.run(
        "delete from billing.bill_replacements where order_id = :order and new_bill_id is null", order=order_id
    )
    left = await context.tx.all(
        "select b.id, b.total from billing.bills b where b.id = any(:bills)"
        " and not exists (select from billing.bill_replacements r where r.old_bill_id = b.id)",
        bills=bills,
    )
    await note_new_total(context, [row.id for row in left], 0, approval)
    return sum(row.total for row in left)


async def total_of(context: Context, bills: Sequence[UUID]) -> int:
    total: int = await context.tx.value(
        "select coalesce(sum(total), 0)::bigint from billing.bills where id = any(:ids)", ids=list(bills)
    )
    return total


async def old_numbers(context: Context, bill: UUID) -> list[str]:
    """For the line "Replaces bill A2412"."""
    rows = await context.tx.all(
        "select n.short from billing.bill_replacements r join billing.bills b on b.id = r.old_bill_id"
        " join billing.bill_numbers n on n.id = b.number_id where r.new_bill_id = :bill order by n.number",
        bill=bill,
    )
    return [row.short for row in rows]


# ---------- planned parts of a payment
@dataclass(frozen=True)
class Part:
    id: UUID
    from_name: str | None
    mode: str
    amount: int


async def parts_of(context: Context, orders: Sequence[UUID]) -> dict[UUID, list[Part]]:
    parts: dict[UUID, list[Part]] = {order: [] for order in orders}
    for row in await context.tx.all(
        "select order_id, id, from_name, mode, amount from billing.bill_parts where order_id = any(:ids) order by position",
        ids=list(orders),
    ):
        parts[row.order_id].append(Part(row.id, row.from_name, row.mode, row.amount))
    return parts


async def save_parts(context: Context, order_id: UUID, parts: Sequence[Part]) -> None:
    await context.tx.run("delete from billing.bill_parts where order_id = :order", order=order_id)
    await context.tx.run_each(
        "insert into billing.bill_parts (id, restaurant_id, order_id, position, from_name, mode, amount)"
        " values (:id, :restaurant, :order, :position, :from_name, :mode, :amount)",
        [
            {**vars(part), "restaurant": context.restaurant_id, "order": order_id, "position": position}
            for position, part in enumerate(parts)
        ],
    )


async def drop_part(context: Context, part: UUID) -> None:
    await context.tx.run("delete from billing.bill_parts where id = :id", id=part)


# ---------- paper
async def paper(context: Context, bill: UUID) -> tuple[Row[Any], Sequence[Row[Any]], Sequence[Row[Any]], str]:
    """The bill, its lines and its taxes, and the reason of a discount."""
    row = await context.tx.one(
        "select b.*, n.short, n.text as number from billing.bills b join billing.bill_numbers n on n.id = b.number_id where b.id = :id",
        id=bill,
    )
    if row is None:
        raise RuntimeError("A print job always has its bill")
    lines = await context.tx.all("select * from billing.bill_lines where bill_id = :id order by position", id=bill)
    taxes = await context.tx.all(
        "select kind, rate, taxable, amount from billing.bill_taxes where bill_id = :id order by rate, kind", id=bill
    )
    reason = await context.tx.value(
        "select reason from billing.bill_adjustments where bill_id = :id and kind = 'discount'", id=bill
    )
    return row, lines, taxes, reason or ""


# ---------- figures. Every sales figure in Kosh comes from here.
async def sales(context: Context, outlet: UUID, first: date, last: date) -> Row[Any]:
    """The sales of a period: paid, on account and unpaid bills."""
    row = await context.tx.one(
        "select count(*) as bills, coalesce(sum(taxable), 0)::bigint as before_tax, coalesce(sum(cgst), 0)::bigint as cgst,"
        " coalesce(sum(sgst), 0)::bigint as sgst, coalesce(sum(round_off), 0)::bigint as round_off,"
        " coalesce(sum(total), 0)::bigint as total, coalesce(sum(discount + points), 0)::bigint as discounts"
        " from billing.bills where outlet_id = :outlet and state in ('paid', 'on-account', 'unpaid')"
        " and business_day between :first and :last",
        outlet=outlet, first=first, last=last,
    )  # fmt: skip
    if row is None:
        raise RuntimeError("A sum always has a row")
    return row


async def sales_of_captain(context: Context, person: UUID, day: date) -> int:
    amount: int = await context.tx.value(
        "select coalesce(sum(b.total), 0)::bigint from billing.bills b join orders.orders o on o.id = b.order_id"
        " where o.captain_id = :person and b.business_day = :day and b.state in ('paid', 'on-account', 'unpaid')",
        person=person, day=day,
    )  # fmt: skip
    return amount


async def finished_on(context: Context, outlet: UUID, day: date) -> list[UUID]:
    """The orders whose sale counts for this day, newest first."""
    rows = await context.tx.all(
        "select order_id from billing.bills where outlet_id = :outlet and business_day = :day"
        " and state in ('paid', 'on-account', 'unpaid') order by finished_at desc, id desc",
        outlet=outlet, day=day,
    )  # fmt: skip
    return [row.order_id for row in rows]


async def often_with(context: Context, dish: UUID, most: int) -> list[UUID]:
    """Dishes that guests often had together with this one in the last three months."""
    rows = await context.tx.all(
        "select o.dish_id from billing.bill_lines l join billing.bills b on b.id = l.bill_id"
        " join billing.bill_lines o on o.bill_id = l.bill_id and o.dish_id <> l.dish_id"
        " where l.dish_id = :dish and b.business_day > current_date - 90 and b.state in ('paid', 'on-account')"
        " group by o.dish_id having count(distinct o.bill_id) >= 3 order by count(distinct o.bill_id) desc, o.dish_id limit :most",
        dish=dish, most=most,
    )  # fmt: skip
    return [row.dish_id for row in rows]


async def goes_together(context: Context, outlet: UUID) -> dict[UUID, list[UUID]]:
    """For each dish, others that guests lately had with it. For a whole menu at once, so it looks at the last 300 bills only."""
    rows = await context.tx.all(
        "with lately as (select id from billing.bills where outlet_id = :outlet and state in ('paid', 'on-account')"
        " order by business_day desc, id desc limit 300),"
        " lines as (select distinct l.bill_id, l.dish_id from billing.bill_lines l join lately on lately.id = l.bill_id)"
        " select one.dish_id, other.dish_id as with_id from lines one join lines other"
        " on other.bill_id = one.bill_id and other.dish_id <> one.dish_id"
        " group by 1, 2 having count(*) >= 3 order by one.dish_id, count(*) desc, other.dish_id",
        outlet=outlet,
    )
    together: dict[UUID, list[UUID]] = {}
    for row in rows:
        together.setdefault(row.dish_id, []).append(row.with_id)
    return together


async def cancelled_on(context: Context, outlet: UUID, day: date) -> tuple[int, int]:
    """Printed bills that were cancelled without a new one."""
    row = await context.tx.one(
        "select count(*) as bills, coalesce(sum(total), 0)::bigint as total from billing.bills"
        " where outlet_id = :outlet and business_day = :day and state = 'cancelled'",
        outlet=outlet, day=day,
    )  # fmt: skip
    return (row.bills, row.total) if row else (0, 0)


async def unpaid_on(context: Context, outlet: UUID, day: date) -> list[Row[Any]]:
    return list(await context.tx.all(
        "select order_id, total from billing.bills where outlet_id = :outlet and business_day = :day and state = 'unpaid'",
        outlet=outlet, day=day,
    ))  # fmt: skip
