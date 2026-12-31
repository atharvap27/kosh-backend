"""What is in the store of each outlet. Quantities are thousandths of a unit, so 250 is 250 g.

How much there is, is the sum of the entries. It is also kept beside the item, and both change together in `_move`.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.stock import suppliers
from kosh.stock.forecast import KNOWS_AFTER, LOOKS_BACK, Kitchen, Use, runs_out, urgency, usual_order

type Kind = Literal["opening", "delivery", "use", "cancelled", "waste", "count", "adjust", "below-zero"]


def worth(price: int, quantity: int) -> int:
    """What so many thousandths of a unit cost."""
    return round(price * abs(quantity) / 1000)


# ---------- what goes in and out
@dataclass(frozen=True)
class Why:
    kind: Kind
    day: date
    reason: str = ""
    source: UUID | None = None


async def _move(context: Context, item: UUID, change: int, why: Why) -> None:
    """Items are always changed in the order of their IDs, so that two bills never wait for each other in a circle."""
    row = await context.tx.one(
        "update stock.outlet_items set quantity = quantity + :change where outlet_id = :outlet and item_id = :item"
        " returning quantity, price",
        change=change, outlet=context.outlet_id, item=item,
    )  # fmt: skip
    if row is not None:
        await _write(context, item, change, why, left=row.quantity, cost=worth(row.price, change))


async def _write(context: Context, item: UUID | None, change: int, why: Why, *, left: int, cost: int) -> None:
    await context.tx.run(
        "insert into stock.entries (id, restaurant_id, outlet_id, item_id, kind, quantity, left_after, cost, reason, source_id, business_day, person_id)"
        " values (:id, :restaurant, :outlet, :item, :kind, :quantity, :left, :cost, :reason, :source, :day, :person)",
        id=uuid7(), restaurant=context.restaurant_id, outlet=context.outlet_id, item=item, kind=why.kind, quantity=change, left=left,
        cost=cost, reason=why.reason, source=why.source, day=why.day, person=context.person,
    )  # fmt: skip


async def _shown(context: Context, item: UUID, day: date) -> int:
    """What the screen says there is. If more was used than Kosh knew, the store starts again from zero."""
    row = await context.tx.one(
        "select quantity from stock.outlet_items where outlet_id = :outlet and item_id = :item for update",
        outlet=context.outlet_id, item=item,
    )  # fmt: skip
    if row is None:
        raise not_found("This item")
    if row.quantity < 0:
        await _move(context, item, -row.quantity, Why("below-zero", day))
    return max(0, row.quantity)


async def deliver(context: Context, item: UUID, quantity: int, supplier: str, order: UUID, day: date) -> None:
    await _shown(context, item, day)
    await _move(context, item, quantity, Why("delivery", day, supplier, order))


async def adjust(context: Context, item: UUID, there_is: int, reason: str, day: date) -> int:
    """Returns the difference."""
    change = there_is - await _shown(context, item, day)
    if change:
        await _move(context, item, change, Why("adjust", day, reason))
    return change


async def throw_away(context: Context, item: UUID, quantity: int, reason: str, day: date) -> int:
    """Returns what it was worth."""
    if quantity > await _shown(context, item, day):
        raise refused("There is not that much in stock. Count it first.")
    await _move(context, item, -quantity, Why("waste", day, reason))
    return worth((await get(context, item)).price, quantity)


async def use(context: Context, dishes: Mapping[UUID, int], why: Why) -> None:
    """Takes the ingredients of these dishes out. Doing it again for the same bill changes nothing."""
    if await context.tx.value("select 1 from stock.entries where source_id = :source limit 1", source=why.source):
        return
    rows = await context.tx.all(
        "select dish_id, item_id, quantity, cost from stock.recipe_lines where dish_id = any(:dishes)",
        dishes=list(dishes),
    )
    used: dict[UUID, int] = {}
    for row in rows:
        if row.item_id:
            used[row.item_id] = used.get(row.item_id, 0) + row.quantity * dishes[row.dish_id]
    for item in sorted(used):
        await _move(context, item, -used[item], why)
    spices = sum(row.cost * dishes[row.dish_id] for row in rows)
    if spices:
        await _write(context, None, 0, why, left=0, cost=spices)


# ---------- the items
@dataclass(frozen=True)
class NewItem:
    id: UUID
    name: str
    unit: str
    kind: str
    place: str
    quantity: int
    price: int
    supplier: UUID | None


async def add(context: Context, items: Sequence[NewItem], day: date) -> None:
    """An item that another outlet has already is the same item, so the recipes fit here too."""
    for new in items:
        known = await context.tx.one(
            "select i.id, i.name, i.unit, exists (select from stock.outlet_items o where o.item_id = i.id and o.outlet_id = :outlet) as is_here"
            " from stock.items i where lower(i.name) = lower(:name)",
            outlet=context.outlet_id, name=new.name,
        )  # fmt: skip
        if new.supplier:
            await suppliers.get(context, new.supplier)
        if known and known.is_here:
            raise refused(f"{known.name} is in your stock already.")
        if known and known.unit != new.unit:
            raise refused(f"{known.name} is counted in {known.unit} at your other outlet. Use the same here.")
        item = known.id if known else new.id
        if not known:
            await context.tx.run(
                "insert into stock.items (id, restaurant_id, name, unit, kind) values (:id, :restaurant, :name, :unit, :kind)",
                id=item, restaurant=context.restaurant_id, name=new.name, unit=new.unit, kind=new.kind,
            )  # fmt: skip
        await context.tx.run(
            "insert into stock.outlet_items (restaurant_id, outlet_id, item_id, place, supplier_id, price, price_before)"
            " values (:restaurant, :outlet, :item, :place, :supplier, :price, :price)",
            restaurant=context.restaurant_id, outlet=context.outlet_id, item=item, place=new.place, supplier=new.supplier,
            price=new.price,
        )  # fmt: skip
        if new.quantity:
            await _move(context, item, new.quantity, Why("opening", day))


async def get(context: Context, item: UUID) -> Row[Any]:
    """`name`, `unit`, `price` and `supplier_id` of an item of this outlet."""
    row = await context.tx.one(
        "select i.name, i.unit, o.price, o.supplier_id from stock.items i join stock.outlet_items o on o.item_id = i.id"
        " where o.outlet_id = :outlet and i.id = :item",
        outlet=context.outlet_id, item=item,
    )  # fmt: skip
    if row is None:
        raise not_found("This item")
    return row


async def set_first_prices(context: Context, items: Mapping[UUID, tuple[int, int]], day: date) -> None:
    """What the restaurant pays for new items, and how much of each is there: `price` and `quantity`."""
    for item, (price, quantity) in sorted(items.items()):
        await get(context, item)
        await context.tx.run(
            "update stock.outlet_items set price = :price, price_before = :price where outlet_id = :outlet and item_id = :item",
            price=price, outlet=context.outlet_id, item=item,
        )  # fmt: skip
        change = quantity - await _shown(context, item, day)
        if change:
            await _move(context, item, change, Why("opening", day))


async def new_price(context: Context, item: UUID, price: int) -> None:
    await context.tx.run(
        "update stock.outlet_items set price_before = price, price = :price"
        " where outlet_id = :outlet and item_id = :item and price <> :price",
        price=price, outlet=context.outlet_id, item=item,
    )  # fmt: skip


@dataclass(frozen=True)
class Item:
    """An item as the stock page shows it."""

    id: UUID
    name: str
    unit: str
    kind: str
    place: str
    quantity: int
    price: int
    price_before: int
    supplier_id: UUID | None
    supplier: str
    runs_out_at: datetime | None
    # Something uses it, but not for long enough to say when it runs out.
    is_learning: bool
    urgency: str
    used_each_day: int
    usual_order: int
    # Zero unless it has to be ordered now.
    suggested: int
    coming: int


async def levels(context: Context, kitchen: Kitchen) -> list[Item]:
    """Everything in the store, with what runs out first at the top."""
    rows = await context.tx.all(
        "select i.id, i.name, i.unit, i.kind, o.place, greatest(o.quantity, 0) as quantity, o.price, o.price_before, o.supplier_id,"
        " coalesce(s.name, '') as supplier, (exists (select from stock.recipe_lines where item_id = i.id) and not exists (select from stock.entries where outlet_id = o.outlet_id and item_id = i.id and kind = 'use')) as is_new,"
        " (select coalesce(sum(l.quantity), 0)::bigint from stock.purchase_order_lines l join stock.purchase_orders p on p.id = l.order_id"
        "   where l.item_id = i.id and p.outlet_id = :outlet and p.status in ('sent', 'confirmed')) as coming,"
        " (select l.quantity from stock.purchase_order_lines l join stock.purchase_orders p on p.id = l.order_id"
        "   where l.item_id = i.id and p.outlet_id = :outlet and p.status = 'received' order by p.received_at desc limit 1) as last_ordered"
        " from stock.outlet_items o join stock.items i on i.id = o.item_id left join stock.suppliers s on s.id = o.supplier_id"
        " where o.outlet_id = :outlet order by i.name",
        outlet=context.outlet_id,
    )  # fmt: skip
    uses = await _uses(context, kitchen.today)
    items = []
    for row in rows:
        used = uses.get(row.id, Use())
        at = runs_out(row.quantity, used, kitchen)
        how = urgency(at, kitchen)
        usual = usual_order(used, row.kind, row.last_ordered)
        facts = row._asdict()
        del facts["last_ordered"], facts["is_new"]
        items.append(
            Item(
                **facts, runs_out_at=at, is_learning=row.is_new or (row.id in uses and not used.is_known), urgency=how,
                used_each_day=round(used.each_day), usual_order=usual, suggested=max(0, usual - kitchen.less.get(row.id, 0)) if how != "good" and not row.coming else 0,
            )
        )  # fmt: skip
    return sorted(items, key=lambda item: (item.runs_out_at is None, item.runs_out_at or kitchen.now))


async def _uses(context: Context, today: date) -> dict[UUID, Use]:
    """What each item lost on the weekdays of the last four weeks. Today is not over, so it does not count."""
    rows = await context.tx.all(
        "select e.item_id, f.first_day, extract(isodow from e.business_day)::integer - 1 as weekday,"
        " coalesce(-sum(e.quantity) filter (where e.business_day < :today), 0)::bigint as used"
        " from stock.entries e join (select item_id, min(business_day) as first_day from stock.entries"
        "   where outlet_id = :outlet and kind = 'use' and item_id is not null group by 1) f on f.item_id = e.item_id"
        " where e.outlet_id = :outlet and e.kind in ('use', 'cancelled') and e.business_day between :first and :today group by 1, 2, 3",
        outlet=context.outlet_id, first=today - timedelta(days=LOOKS_BACK), today=today,
    )  # fmt: skip
    by_item: dict[UUID, tuple[date, dict[int, int]]] = {}
    for row in rows:
        by_item.setdefault(row.item_id, (row.first_day, {}))[1][row.weekday] = row.used
    uses = {}
    for item, (first, used) in by_item.items():
        starts = max(first, today - timedelta(days=LOOKS_BACK))
        days = [(starts + timedelta(days=ahead)).weekday() for ahead in range((today - starts).days)]
        weekdays = tuple(used.get(weekday, 0) / max(1, days.count(weekday)) for weekday in range(7))
        uses[item] = Use(weekdays, is_known=first <= today - timedelta(days=KNOWS_AFTER))
    return uses


async def lasts_until(context: Context, kitchen: Kitchen, arriving: Mapping[UUID, int]) -> dict[UUID, datetime | None]:
    """When these items run out if so much more of each arrives."""
    uses = await _uses(context, kitchen.today)
    there = await context.tx.all(
        "select item_id, greatest(quantity, 0) as quantity from stock.outlet_items where outlet_id = :outlet and item_id = any(:items)",
        outlet=context.outlet_id, items=list(arriving),
    )  # fmt: skip
    return {
        row.item_id: runs_out(row.quantity + arriving[row.item_id], uses.get(row.item_id, Use()), kitchen)
        for row in there
    }


async def history(context: Context, item: UUID, most: int) -> Sequence[Row[Any]]:
    """The newest first. All bills of a day are one line, with how many dishes use the item."""
    return await context.tx.all(
        "select * from (select max(at) as at, (array_agg(id order by at desc, id desc))[1] as id, 'use' as kind, '' as reason, sum(quantity)::bigint as quantity, (array_agg(left_after order by at desc, id desc))[1] as left_after,"
        "   '' as by, (select count(distinct dish_id) from stock.recipe_lines where item_id = :item) as dishes"
        "   from stock.entries where outlet_id = :outlet and item_id = :item and kind = 'use' group by business_day"
        " union all select e.at, e.id, e.kind, e.reason, e.quantity, e.left_after, coalesce(p.name, 'Kosh'), 0"
        "   from stock.entries e left join identity.people p on p.id = e.person_id"
        "   where e.outlet_id = :outlet and e.item_id = :item and e.kind <> 'use') h order by at desc, id desc limit :most",
        outlet=context.outlet_id, item=item, most=most,
    )  # fmt: skip


async def used_by_day(context: Context, item: UUID, first: date, last: date) -> dict[date, int]:
    rows = await context.tx.all(
        "select business_day as day, -sum(quantity)::bigint as used from stock.entries where outlet_id = :outlet and item_id = :item"
        " and kind in ('use', 'cancelled') and business_day between :first and :last group by 1",
        outlet=context.outlet_id, item=item, first=first, last=last,
    )  # fmt: skip
    return {row.day: row.used for row in rows}


# ---------- counting
async def count_so_far(context: Context) -> dict[UUID, Row[Any]]:
    rows = await context.tx.all(
        "select item_id, counted, reason from stock.count_lines where outlet_id = :outlet", outlet=context.outlet_id
    )
    return {row.item_id: row for row in rows}


async def save_count_line(context: Context, item: UUID, counted: int | None, reason: str) -> None:
    await get(context, item)
    await context.tx.run(
        "insert into stock.count_lines (restaurant_id, outlet_id, item_id, counted, reason) values (:restaurant, :outlet, :item, :counted, :reason)"
        " on conflict (outlet_id, item_id) do update set counted = excluded.counted, reason = excluded.reason",
        restaurant=context.restaurant_id, outlet=context.outlet_id, item=item, counted=counted, reason=reason,
    )  # fmt: skip


async def finish_count(context: Context, day: date) -> int:
    """Puts the counted numbers into the stock. Returns how many items changed."""
    changed = 0
    for item, line in sorted((await count_so_far(context)).items()):
        if line.counted is None:
            continue
        change = line.counted - await _shown(context, item, day)
        # Also when nothing is missing, so that it is known when someone last counted.
        await _move(context, item, change, Why("count", day, line.reason))
        changed += change != 0
    await context.tx.run("delete from stock.count_lines where outlet_id = :outlet", outlet=context.outlet_id)
    return changed


async def wasted(context: Context, since: date) -> Sequence[Row[Any]]:
    """What was thrown away, the newest first."""
    return await context.tx.all(
        "select e.id, e.at, e.business_day as day, e.item_id, i.name, -e.quantity as quantity, i.unit, e.reason, coalesce(p.name, 'Kosh') as by, e.cost"
        " from stock.entries e join stock.items i on i.id = e.item_id left join identity.people p on p.id = e.person_id"
        " where e.outlet_id = :outlet and e.kind = 'waste' and e.business_day >= :since order by e.at desc",
        outlet=context.outlet_id, since=since,
    )  # fmt: skip
