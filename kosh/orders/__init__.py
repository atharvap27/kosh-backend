"""What tables and takeaway guests want. An order changes all evening; the legal bill is made from it in `billing`.

An order is loaded and locked as a whole, changed by plain functions, and saved again. So two people who add a dish at
the same moment wait for each other, and no dish is lost.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import date, datetime
from typing import Any, Literal, NamedTuple
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found, refused

type Kind = Literal["dine-in", "takeaway", "pickup"]
type KitchenState = Literal["not-sent", "cooking", "ready", "served"]
MOST_TABS = 3
WHOLE = 1000  # Quantities are thousandths in the database.


@dataclass(frozen=True)
class AddOn:
    name: str
    price: int
    hindi: str = ""


@dataclass
class Line:
    id: UUID
    dish_id: UUID
    code: int
    name: str
    name_hindi: str
    size: str | None
    add_ons: tuple[AddOn, ...]
    note: str
    quantity: int
    unit_price: int
    gst_rate: int
    hsn: str
    station: str
    kitchen: KitchenState = "not-sent"
    ready_at: datetime | None = None
    served_by: UUID | None = None

    @property
    def is_sent(self) -> bool:
        return self.kitchen != "not-sent"

    @property
    def details(self) -> str:
        """Size, add-ons and note as one line of text."""
        return ", ".join(part for part in (self.size, *(each.name for each in self.add_ons), self.note) if part)

    def is_like(self, other: Line) -> bool:
        """The same dish at the same price, in the same state in the kitchen."""

        def look(line: Line) -> tuple[object, ...]:
            names = tuple(each.name for each in line.add_ons)
            return line.dish_id, line.size, line.note, line.unit_price, line.gst_rate, names, line.kitchen

        return look(self) == look(other)


@dataclass
class Order:
    id: UUID
    outlet_id: UUID
    channel: str
    kind: Kind
    business_day: date
    rounding: Literal["nearest", "down"]
    service_gst: int
    points_for_rupee: int
    opened_at: datetime
    state: str = "open"
    table_id: UUID | None = None
    moved_from_id: UUID | None = None
    token: str | None = None
    part: str | None = None
    guests: int = 0
    captain_id: UUID | None = None
    customer_id: UUID | None = None
    company_gstin: str = ""
    company_name: str = ""
    company_address: str = ""
    ready_at: datetime | None = None
    discount_kind: str | None = None
    discount_value: int | None = None
    discount_reason: str | None = None
    discount_by: UUID | None = None
    discount_approval_id: UUID | None = None
    points_used: int = 0
    service_charge: int = 0
    online_charge: int = 0
    opened_by: UUID | None = None
    device_id: UUID | None = None
    # The till that worked on it last. Without a connection, the bill stays with that till.
    till_id: UUID | None = None
    asked_at: datetime | None = None
    asked_by: UUID | None = None
    asked_pay_by: str | None = None
    # What the guest wants to give the captain, in paise.
    asked_tip: int = 0
    held_at: datetime | None = None
    held_by: UUID | None = None
    hold_reason: str | None = None
    closed_at: datetime | None = None
    closed_by: UUID | None = None
    close_reason: str | None = None
    joined_into_id: UUID | None = None
    lines: list[Line] = field(default_factory=list)
    _saved_lines: dict[UUID, Line] = field(default_factory=dict, repr=False)

    def line(self, line_id: UUID) -> Line:
        for line in self.lines:
            if line.id == line_id:
                return line
        raise not_found("This dish")

    def nobody_asks(self) -> None:
        """Nobody asks for the bill any more, or it changed since."""
        self.asked_at = self.asked_by = self.asked_pay_by = None
        self.asked_tip = 0

    @property
    def unsent(self) -> list[Line]:
        return [line for line in self.lines if not line.is_sent]


ORDER_COLUMNS = [each.name for each in fields(Order) if each.name not in ("lines", "_saved_lines")]
LINE_COLUMNS = [each.name for each in fields(Line) if each.name != "add_ons"]


# ---------- plain rules
def place_line(lines: list[Line], line: Line, onto: UUID | None = None) -> None:
    """Joins a line to an equal one, or adds it at the end. `onto` is the line that the app already shows it on."""
    for other in lines:
        if other is not line and (other.id == onto if onto else other.id != line.id and other.is_like(line)):
            other.quantity += line.quantity
            return
    line.id = onto or line.id
    lines.append(line)


def set_quantity(order: Order, line_id: UUID, quantity: int, extra_on: UUID | None = None) -> None:
    """More of a dish that the kitchen already has becomes a new line. Less of it needs a cancellation."""
    line = order.line(line_id)
    if line.is_sent:
        if quantity < line.quantity:
            raise refused("This dish is already with the kitchen. Cancel it instead.")
        if quantity > line.quantity:
            extra = replace(
                line, id=uuid7(), quantity=quantity - line.quantity, kitchen="not-sent", ready_at=None, served_by=None
            )
            place_line(order.lines, extra, extra_on)
    elif quantity > 0:
        line.quantity = quantity
    else:
        order.lines.remove(line)


def change_line(order: Order, line_id: UUID, changed: Line) -> None:
    old = order.line(line_id)
    if old.is_sent:
        raise refused("This dish is already with the kitchen.")
    changed.id = old.id
    order.lines[order.lines.index(old)] = changed
    twin = next((other for other in order.lines if other is not changed and other.is_like(changed)), None)
    if twin:
        twin.quantity += changed.quantity
        order.lines.remove(changed)


def take_off(order: Order, line: Line, quantity: int) -> None:
    line.quantity -= quantity
    if line.quantity <= 0:
        order.lines.remove(line)


def mark_sent(order: Order, sent: Sequence[Line], ready_at: datetime, onto: Mapping[UUID, UUID] | None = None) -> None:
    order.lines = [line for line in order.lines if line not in sent]
    for line in sent:
        place_line(order.lines, replace(line, kitchen="cooking", ready_at=ready_at), (onto or {}).get(line.id))


def follow_kitchen(
    order: Order, dishes: set[UUID], still_waiting: set[UUID], *, ready: bool, now: datetime, expected: datetime
) -> None:
    """Shows on the order what the kitchen has just finished, or started again."""
    for line in order.lines:
        if (
            ready
            and line.kitchen == "cooking"
            and (not still_waiting or (line.dish_id in dishes and line.dish_id not in still_waiting))
        ):
            line.kitchen, line.ready_at = ("ready" if order.kind == "dine-in" else "served"), now
        elif not ready and line.kitchen in ("ready", "served") and line.dish_id in dishes:
            line.kitchen, line.ready_at, line.served_by = "cooking", expected, None


@dataclass(frozen=True)
class Share:
    """Some of a line that goes on one of the new bills. The app may have made the ID that it has there."""

    line: UUID
    quantity: int
    new: UUID | None = None


def split_lines(order: Order, groups: Sequence[Sequence[Share]]) -> list[list[Line]]:
    """The lines of each new bill. Together they must be exactly what is on the order."""
    parts = [
        [replace(order.line(each.line), id=each.new or uuid7(), quantity=each.quantity) for each in group if each.quantity > 0]
        for group in groups
    ]  # fmt: skip
    wanted: dict[UUID, int] = {}
    for group in groups:
        for each in group:
            wanted[each.line] = wanted.get(each.line, 0) + max(each.quantity, 0)
    if wanted != {line.id: line.quantity for line in order.lines}:
        raise refused("The dishes changed while you were splitting. Look at the bill again.")
    return [lines for lines in parts if lines]


def free_part_names(order: Order, others: Sequence[Order]) -> list[str]:
    """Letters for the bills of a split, without those already used at the same table."""
    used = {
        other.part for other in others
        if other.id != order.id and (other.table_id == order.table_id if order.table_id else other.token == order.token)
    }  # fmt: skip
    return [letter for letter in "ABCDEFGH" if letter not in used]


# ---------- loading and saving
async def _load(context: Context, where: str, *, lock: bool = False, **values: object) -> list[Order]:
    rows = await context.tx.all(
        f"select {', '.join(ORDER_COLUMNS)} from orders.orders where {where}{' for update' if lock else ''}",  # noqa: S608
        **values,
    )
    if not rows:
        return []
    lines: dict[UUID, list[Line]] = {row.id: [] for row in rows}
    for row in await context.tx.all(
        f"select l.order_id, {', '.join('l.' + name for name in LINE_COLUMNS)},"  # noqa: S608
        " (select jsonb_agg(jsonb_build_array(a.name, a.price, a.name_hindi) order by a.position)"
        "  from orders.order_line_add_ons a where a.line_id = l.id) as add_ons"
        " from orders.order_lines l where l.order_id = any(:ids) order by l.position, l.id",
        ids=list(lines),
    ):
        content = {name: getattr(row, name) for name in LINE_COLUMNS}
        content["quantity"] //= WHOLE
        lines[row.order_id].append(Line(**content, add_ons=tuple(AddOn(*each) for each in row.add_ons or [])))
    return [
        Order(**row._asdict(), lines=lines[row.id], _saved_lines={line.id: replace(line) for line in lines[row.id]})
        for row in rows
    ]


async def open_orders(context: Context, outlet: UUID, *, lock: bool = False) -> list[Order]:
    return await _load(
        context, "outlet_id = :outlet and state = 'open' order by opened_at, id", lock=lock, outlet=outlet
    )


async def find(context: Context, ids: Sequence[UUID]) -> list[Order]:
    return await _load(context, "id = any(:ids) and outlet_id = :outlet", ids=list(ids), outlet=context.outlet)


async def lock(context: Context, order_id: UUID, *, also_closed: bool = False) -> Order:
    """From here on, nobody else changes this order until the transaction ends."""
    found = await _load(context, "id = :id and outlet_id = :outlet", lock=True, id=order_id, outlet=context.outlet)
    if not found or found[0].state in ("cancelled", "joined"):
        raise not_found("This bill")
    if found[0].state == "closed" and not also_closed:
        raise refused("This bill is already paid.")
    return found[0]


async def lock_any(context: Context, order_id: UUID) -> Order:
    """Also one that was cancelled meanwhile: money for it must not get lost."""
    found = await _load(context, "id = :id", lock=True, id=order_id)
    if not found:
        raise not_found("This bill")
    return found[0]


async def lock_open(context: Context, ids: Sequence[UUID]) -> list[Order]:
    """Those that are still open, always in the same order."""
    return await _load(context, "id = any(:ids) and state = 'open' order by id", lock=True, ids=list(ids))


async def lock_both(context: Context, one: UUID, other: UUID) -> tuple[Order, Order]:
    """Always in the same order, so that two people who join the same tables do not block each other."""
    if one == other:
        raise refused("These are the same bill.")
    first, second = [await lock(context, each) for each in sorted((one, other))]
    return (first, second) if first.id == one else (second, first)


async def add(context: Context, order: Order) -> None:
    """The app may have made the ID. Another restaurant's ID is refused like one that was used before."""
    order.till_id = context.till
    names = [*ORDER_COLUMNS, "restaurant_id"]
    is_new = await context.tx.run(
        f"insert into orders.orders ({', '.join(names)}) values ({', '.join(':' + name for name in names)})"  # noqa: S608
        " on conflict (id) do nothing",
        **_content(order), restaurant_id=context.restaurant_id,
    )  # fmt: skip
    if not is_new:
        raise refused("This bill was already started. Look at the list of bills.")
    await _save_lines(context, order)


async def save(context: Context, order: Order) -> None:
    order.till_id = context.till or order.till_id
    changes = ", ".join(f"{name} = :{name}" for name in ORDER_COLUMNS if name != "id")
    await context.tx.run(
        f"update orders.orders set {changes}, version = version + 1 where id = :id",  # noqa: S608
        **_content(order),
    )
    await _save_lines(context, order)


def _content(order: Order) -> dict[str, object]:
    return {name: getattr(order, name) for name in ORDER_COLUMNS}


async def _save_lines(context: Context, order: Order) -> None:
    before, tx = order._saved_lines, context.tx
    gone = [line_id for line_id in before if all(line.id != line_id for line in order.lines)]
    if gone:
        await tx.run("delete from orders.order_lines where id = any(:ids)", ids=gone)
    # The place on the bill only matters between lines, so a line keeps the number that it got.
    first = 1 + (await tx.value("select max(position) from orders.order_lines where order_id = :id", id=order.id) or 0)
    changed = [line for line in order.lines if line.id in before and before[line.id] != line]
    new = [line for line in order.lines if line.id not in before]
    same = {"restaurant_id": context.restaurant_id, "order_id": order.id}
    content = {
        line.id: {name: getattr(line, name) for name in LINE_COLUMNS} | {"quantity": line.quantity * WHOLE}
        for line in changed + new
    }
    names = [*LINE_COLUMNS, "restaurant_id", "order_id", "position"]
    await tx.run_each(
        f"insert into orders.order_lines ({', '.join(names)}) values ({', '.join(':' + name for name in names)})",  # noqa: S608
        [{**content[line.id], **same, "position": first + index} for index, line in enumerate(new)],
    )
    await tx.run_each(
        f"update orders.order_lines set {', '.join(f'{name} = :{name}' for name in LINE_COLUMNS if name != 'id')} where id = :id",  # noqa: S608
        [content[line.id] for line in changed],
    )
    rewritten = [line for line in changed if before[line.id].add_ons != line.add_ons]
    if rewritten:
        await tx.run(
            "delete from orders.order_line_add_ons where line_id = any(:ids)", ids=[line.id for line in rewritten]
        )
    await tx.run_each(
        "insert into orders.order_line_add_ons (restaurant_id, line_id, position, name, name_hindi, price)"
        " values (:restaurant, :line, :position, :name, :hindi, :price)",
        [
            {"restaurant": context.restaurant_id, "line": line.id, "position": position, **vars(add_on)}
            for line in new + rewritten
            for position, add_on in enumerate(line.add_ons)
        ],
    )
    order._saved_lines = {line.id: replace(line) for line in order.lines}


def close(
    context: Context,
    order: Order,
    state: Literal["closed", "cancelled", "joined"],
    at: datetime,
    reason: str | None = None,
) -> None:
    order.state, order.closed_at, order.closed_by, order.close_reason = state, at, context.person, reason
    order.held_at = order.held_by = order.hold_reason = None


async def next_takeaway(context: Context, outlet: UUID, day: date) -> str:
    """Counts from 1 each day. An unused number is given out again if it was the newest."""
    await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 3))", id=str(outlet))
    last = await context.tx.value(
        "select max(token::integer) from orders.orders where outlet_id = :outlet and business_day = :day"
        " and kind = 'takeaway' and state <> 'cancelled'",
        outlet=outlet, day=day,
    )  # fmt: skip
    return str((last or 0) + 1)


async def lock_tables(context: Context, *tables: UUID) -> None:
    """Two people who seat guests at one table at the same moment wait for each other."""
    for table in sorted(tables):
        await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 4))", id=str(table))


async def at_table(context: Context, table: UUID, *, lock: bool = False) -> list[Order]:
    return await _load(context, "table_id = :table and state = 'open' order by opened_at, id", lock=lock, table=table)


async def finished_at(context: Context, table: UUID, since: datetime) -> list[Order]:
    """Bills of this table that were paid since then, oldest first."""
    return await _load(
        context, "table_id = :table and state = 'closed' and closed_at >= :since order by closed_at, id", table=table, since=since
    )  # fmt: skip


# ---------- tabs of a till
async def tabs(context: Context) -> list[UUID]:
    """Newest first."""
    rows = await context.tx.all(
        "select t.order_id from orders.open_tabs t join orders.orders o on o.id = t.order_id"
        " where t.device_id = :device and o.state = 'open' and o.held_at is null order by t.shown_at desc limit :most",
        device=context.device, most=MOST_TABS,
    )  # fmt: skip
    return [row.order_id for row in rows]


async def show_tab(context: Context, order_id: UUID) -> None:
    if order_id in await tabs(context):
        return
    await context.tx.run(
        "insert into orders.open_tabs (restaurant_id, device_id, order_id) values (:restaurant, :device, :order)"
        " on conflict (device_id, order_id) do update set shown_at = clock_timestamp()",
        restaurant=context.restaurant_id, device=context.device, order=order_id,
    )  # fmt: skip
    await context.tx.run(
        "delete from orders.open_tabs where device_id = :device and order_id <> all(:shown)",
        device=context.device, shown=await tabs(context),
    )  # fmt: skip


async def hide_tab(context: Context, order_id: UUID) -> None:
    await context.tx.run("delete from orders.open_tabs where order_id = :order", order=order_id)


# ---------- figures
async def captain_figures(context: Context, person: UUID, day: date) -> tuple[int, int]:
    """Tables finished and dishes carried out by one person on a day."""
    row: Any = await context.tx.one(
        "select (select count(*) from orders.orders where captain_id = :person and state = 'closed' and business_day = :day) as tables,"
        " (select coalesce(sum(l.quantity), 0) from orders.order_lines l join orders.orders o on o.id = l.order_id"
        "  where l.served_by = :person and l.kitchen = 'served' and o.business_day = :day) as dishes",
        person=person, day=day,
    )  # fmt: skip
    return row.tables, row.dishes // WHOLE


class Stay(NamedTuple):
    """The middle one of many: half of the groups left sooner."""

    times: int
    minutes: float


async def usual_stays(context: Context, since: date, zone: str, at: datetime) -> dict[int, tuple[Stay, Stay]]:
    """How long 1 or 2 (0), 3 or 4 (1) and more people (2) stay: around this hour of this weekday, and at any time.

    A bill that was opened after the meal, or forgotten until the next day, says nothing about it.
    """
    rows = await context.tx.all(
        "select width_bucket(guests, array[3, 5]) as size, count(*) as ever, percentile_cont(0.5) within group (order by minutes) as usual,"
        " count(*) filter (where like_now) as times, percentile_cont(0.5) within group (order by minutes) filter (where like_now) as now"
        " from (select guests, extract(epoch from closed_at - opened_at) / 60 as minutes,"
        "  extract(isodow from business_day) = extract(isodow from cast(:at as timestamptz) at time zone :zone - interval '5 hours')"
        "  and abs(extract(hour from opened_at at time zone :zone) - extract(hour from cast(:at as timestamptz) at time zone :zone)) <= 1 as like_now"
        "  from orders.orders where outlet_id = :outlet and business_day >= :since and kind = 'dine-in' and state = 'closed' and guests > 0) each"
        " where minutes between 10 and 300 group by 1",
        outlet=context.outlet_id, since=since, zone=zone, at=at,
    )  # fmt: skip
    return {row.size: (Stay(row.times, row.now or 0), Stay(row.ever, row.usual)) for row in rows}


async def usual_paying(context: Context, since: date) -> Stay:
    """From asking for the bill until it is paid."""
    row: Any = await context.tx.one(
        "select count(*) as times, coalesce(percentile_cont(0.5) within group (order by extract(epoch from closed_at - asked_at) / 60), 0) as minutes"
        " from orders.orders where outlet_id = :outlet and business_day >= :since and state = 'closed' and closed_at > asked_at",
        outlet=context.outlet_id, since=since,
    )  # fmt: skip
    return Stay(row.times, row.minutes)


async def seats_used(context: Context, outlets: Sequence[UUID], first: date, last: date) -> Sequence[Row[Any]]:
    """How many guests sat at tables of each size."""
    return await context.tx.all(
        "select t.seats, o.guests, count(*) as times from orders.orders o join floor.tables t on t.id = o.table_id"
        " where o.outlet_id = any(:outlets) and o.business_day between :first and :last and o.kind = 'dine-in' and o.state = 'closed'"
        " and o.guests > 0 group by 1, 2 order by 1, 3 desc, 2",
        outlets=list(outlets), first=first, last=last,
    )  # fmt: skip


async def times_at_tables(context: Context, outlets: Sequence[UUID], first: date, last: date) -> Sequence[Row[Any]]:
    """For each weekday, Monday is 0: `tables`, the `minutes` that guests sat, and how many asked for the bill and how long they waited to pay."""
    return await context.tx.all(
        "select extract(isodow from business_day)::integer - 1 as weekday, count(*) as tables,"
        " round(avg(extract(epoch from closed_at - opened_at)) / 60)::integer as minutes, count(asked_at) as asked,"
        " round(avg(extract(epoch from closed_at - asked_at)) / 60)::integer as minutes_to_pay"
        " from orders.orders where outlet_id = any(:outlets) and business_day between :first and :last and kind = 'dine-in' and state = 'closed'"
        " group by 1 order by 1",
        outlets=list(outlets), first=first, last=last,
    )  # fmt: skip
