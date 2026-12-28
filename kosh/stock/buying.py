"""Purchase orders: written, sent, received or cancelled."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Row

from kosh import stock
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.core.times import now
from kosh.stock import suppliers


@dataclass(frozen=True)
class Order:
    row: Row[Any]
    lines: Sequence[Row[Any]]


async def orders(context: Context, order: UUID | None = None, *, most: int = 200) -> list[Order]:
    """The newest first."""
    rows = await context.tx.all(
        "select p.*, s.name as supplier, s.mobile from stock.purchase_orders p join stock.suppliers s on s.id = p.supplier_id"
        " where p.outlet_id = :outlet and (cast(:order as uuid) is null or p.id = :order) order by p.number desc limit :most",
        outlet=context.outlet_id, order=order, most=most,
    )  # fmt: skip
    lines = await context.tx.all(
        "select l.order_id, l.item_id, i.name, i.unit, l.quantity, l.price, l.received, l.billed_price from stock.purchase_order_lines l"
        " join stock.items i on i.id = l.item_id where l.order_id = any(:orders) order by l.order_id, l.position",
        orders=[row.id for row in rows],
    )  # fmt: skip
    return [Order(row, [line for line in lines if line.order_id == row.id]) for row in rows]


async def photo_of(context: Context, order: UUID) -> Row[Any] | None:
    """`id` and `content_type` of the photo of the supplier's bill."""
    return await context.tx.one(
        "select f.id, f.content_type from stock.purchase_orders p join core.files f on f.id = p.photo_id"
        " where p.id = :order and p.outlet_id = :outlet",
        order=order, outlet=context.outlet_id,
    )  # fmt: skip


async def next_number(context: Context) -> int:
    number: int = await context.tx.value("select coalesce(max(number), 0) + 1 from stock.purchase_orders")
    return number


async def save(
    context: Context, order: UUID, supplier: UUID, deliver_by: date, wanted: Mapping[UUID, int], *, send: bool
) -> int:
    """A draft can be changed, a sent order cannot. Returns its number."""
    await suppliers.get(context, supplier)
    # Two people may write an order at the same moment.
    await context.tx.run(
        "select pg_advisory_xact_lock(hashtextextended('purchase orders ' || cast(:restaurant as text), 0))",
        restaurant=str(context.restaurant_id),
    )
    old = await context.tx.one("select number, status, outlet_id from stock.purchase_orders where id = :id", id=order)
    if old and (old.status != "draft" or old.outlet_id != context.outlet_id):
        raise refused(f"PO {old.number} was sent already.")
    number: int = old.number if old else await next_number(context)
    await context.tx.run(
        "insert into stock.purchase_orders (id, restaurant_id, outlet_id, number, supplier_id, status, deliver_by, person_id, sent_at)"
        " values (:id, :restaurant, :outlet, :number, :supplier, :status, :deliver_by, :person, case when :status = 'sent' then now() end)"
        " on conflict (id) do update set supplier_id = excluded.supplier_id, status = excluded.status, deliver_by = excluded.deliver_by,"
        " person_id = excluded.person_id, sent_at = excluded.sent_at",
        id=order, restaurant=context.restaurant_id, outlet=context.outlet_id, number=number, supplier=supplier,
        status="sent" if send else "draft", deliver_by=deliver_by, person=context.person,
    )  # fmt: skip
    await context.tx.run("delete from stock.purchase_order_lines where order_id = :id", id=order)
    prices = {item: (await stock.get(context, item)).price for item in wanted}
    await context.tx.run_each(
        "insert into stock.purchase_order_lines (restaurant_id, order_id, position, item_id, quantity, price)"
        " values (:restaurant, :order, :position, :item, :quantity, :price)",
        [
            {"restaurant": context.restaurant_id, "order": order, "position": position, "item": item, "quantity": quantity, "price": prices[item]}
            for position, (item, quantity) in enumerate(wanted.items(), 1)
        ],
    )  # fmt: skip
    return number


async def _lock(context: Context, order: UUID) -> Row[Any]:
    row = await context.tx.one(
        "select * from stock.purchase_orders where id = :id and outlet_id = :outlet for update",
        id=order, outlet=context.outlet_id,
    )  # fmt: skip
    if row is None:
        raise not_found("This order")
    if row.status in ("received", "cancelled"):
        raise refused(f"PO {row.number} was {row.status} already.")
    return row


async def cancel(context: Context, order: UUID) -> Row[Any]:
    """A draft is thrown away, because nobody else ever saw it."""
    row = await _lock(context, order)
    if row.status == "draft":
        await context.tx.run("delete from stock.purchase_orders where id = :id", id=order)
    else:
        await context.tx.run("update stock.purchase_orders set status = 'cancelled' where id = :id", id=order)
    return row


@dataclass(frozen=True)
class Receipt:
    # By item: how much arrived, and the price on the supplier's bill.
    came: Mapping[UUID, tuple[int, int]]
    bill_number: str
    paid_how: Literal["later", "cash", "upi", "bank"]
    note: str
    photo: UUID | None


async def receive(context: Context, order: UUID, receipt: Receipt, day: date) -> tuple[Row[Any], str, int]:
    """Puts what arrived into the stock, and what it costs into the supplier's dues. Returns the order, the supplier and the amount."""
    row = await _lock(context, order)
    if row.status == "draft":
        raise refused(f"PO {row.number} was not sent yet.")
    if receipt.photo and not await context.tx.value(
        "select 1 from core.files where id = :id and kind = 'supplier-bill'", id=receipt.photo
    ):
        raise not_found("This photo")
    supplier = await suppliers.get(context, row.supplier_id, lock=True)
    lines = await context.tx.all(
        "select item_id, quantity, price from stock.purchase_order_lines where order_id = :id", id=order
    )
    total = 0
    for line in sorted(lines, key=lambda line: line.item_id):
        received, price = receipt.came.get(line.item_id, (line.quantity, line.price))
        await context.tx.run(
            "update stock.purchase_order_lines set received = :received, billed_price = :price where order_id = :order and item_id = :item",
            received=received, price=price, order=order, item=line.item_id,
        )  # fmt: skip
        if received:
            await stock.deliver(context, line.item_id, received, supplier.name, order, day)
            await stock.new_price(context, line.item_id, price)
        total += stock.worth(price, received)
    await context.tx.run(
        "update stock.purchase_orders set status = 'received', received_at = :at, received_on = :day, bill_number = :bill, paid_how = :how,"
        " note = :note, photo_id = :photo where id = :id",
        at=now(), day=day, bill=receipt.bill_number, how=receipt.paid_how, note=receipt.note, photo=receipt.photo, id=order,
    )  # fmt: skip
    if total:
        await suppliers.bought(context, supplier.id, total, day + timedelta(days=supplier.pays_after), day, order)
        if receipt.paid_how != "later":
            await suppliers.paid(context, supplier.id, total, receipt.paid_how, day, order=order)
    return row, supplier.name, total
