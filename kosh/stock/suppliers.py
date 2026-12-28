"""Who the restaurant buys from, and what it owes them. Kosh writes payments down. It does not move money."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found, refused

type Way = Literal["cash", "till", "upi", "bank"]


@dataclass(frozen=True)
class Supplier:
    id: UUID
    name: str
    sells: str
    mobile: str
    pays_after: int


async def everyone(context: Context) -> Sequence[Row[Any]]:
    """With `due`, and `pay_by` of the oldest delivery that is not paid. Payments always count for the oldest ones."""
    return await context.tx.all(
        "with paid as (select supplier_id, sum(amount) as amount from stock.supplier_entries where kind = 'payment' group by 1),"
        " bought as (select supplier_id, pay_by, sum(amount) over (partition by supplier_id order by pay_by, id) as until_then"
        "   from stock.supplier_entries where kind = 'delivery')"
        " select s.id, s.name, s.sells, s.mobile, s.pays_after,"
        " greatest(coalesce((select max(until_then) from bought where supplier_id = s.id), 0) - coalesce(p.amount, 0), 0)::bigint as due,"
        " (select min(b.pay_by) from bought b where b.supplier_id = s.id and b.until_then > coalesce(p.amount, 0)) as pay_by"
        " from stock.suppliers s left join paid p on p.supplier_id = s.id order by pay_by nulls last, s.name"
    )  # fmt: skip


async def get(context: Context, supplier: UUID, *, lock: bool = False) -> Row[Any]:
    row = await context.tx.one(
        f"select id, name, mobile, pays_after from stock.suppliers where id = :id{' for update' if lock else ''}",  # noqa: S608
        id=supplier,
    )
    if row is None:
        raise not_found("This supplier")
    return row


async def save(context: Context, supplier: Supplier) -> None:
    twin = await context.tx.value(
        "select name from stock.suppliers where lower(name) = lower(:name) and id <> :id",
        name=supplier.name, id=supplier.id,
    )  # fmt: skip
    if twin:
        raise refused(f"You have a supplier called {twin} already.")
    await context.tx.run(
        "insert into stock.suppliers (id, restaurant_id, name, sells, mobile, pays_after) values (:id, :restaurant, :name, :sells, :mobile, :pays_after)"
        " on conflict (id) do update set name = excluded.name, sells = excluded.sells, mobile = excluded.mobile, pays_after = excluded.pays_after",
        restaurant=context.restaurant_id, **vars(supplier),
    )  # fmt: skip


async def bought(context: Context, supplier: UUID, amount: int, pay_by: date, day: date, order: UUID) -> None:
    await _write(context, supplier, day, kind="delivery", amount=amount, pay_by=pay_by, order=order)


async def paid(
    context: Context,
    supplier: UUID,
    amount: int,
    how: Way,
    day: date,
    *,
    reference: str = "",
    order: UUID | None = None,
) -> None:
    """Never more than is owed, also if two people press at once."""
    await get(context, supplier, lock=True)
    due = next(row.due for row in await everyone(context) if row.id == supplier)
    if amount > due:
        raise refused("You do not owe that much any more. Look at the amount again.")
    await _write(context, supplier, day, kind="payment", amount=amount, how=how, reference=reference, order=order)


async def _write(
    context: Context, supplier: UUID, day: date, *, kind: str, amount: int, pay_by: date | None = None, how: Way | None = None,
    reference: str = "", order: UUID | None = None,
) -> None:  # fmt: skip
    await context.tx.run(
        "insert into stock.supplier_entries (id, restaurant_id, outlet_id, supplier_id, kind, amount, order_id, pay_by, paid_how, reference, business_day, person_id)"
        " values (:id, :restaurant, :outlet, :supplier, :kind, :amount, :order, :pay_by, :how, :reference, :day, :person)",
        id=uuid7(), restaurant=context.restaurant_id, outlet=context.outlet_id, supplier=supplier, kind=kind, amount=amount, order=order,
        pay_by=pay_by, how=how, reference=reference, day=day, person=context.person,
    )  # fmt: skip
