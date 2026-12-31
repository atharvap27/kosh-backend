"""The kitchen: its stations, and a ticket (KOT) for each order that was sent."""

import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found
from kosh.core.times import now

USUAL_STATION = "Curry & fry"
USUAL_STATIONS = ["Tandoor", "Curry & fry", "Rice", "Drinks & sweets"]
WHOLE = 1000
# Until the kitchen has finished something today.
USUAL_MINUTES = 20
FINISHED_SHOWS_FOR = timedelta(minutes=30)
# A ticket that comes later than this may be cooked already, or not wanted any more.
LATE_AFTER = timedelta(minutes=10)


class Sent(NamedTuple):
    """One dish on its way to the kitchen."""

    dish_id: UUID
    code: int
    name: str
    station: str
    quantity: int
    details: str


class Marked(NamedTuple):
    """What a cook just marked: these dishes of these orders."""

    orders: list[UUID]
    dishes: set[UUID]


async def add_usual_stations(context: Context) -> None:
    await context.tx.run_each(
        "insert into kitchen.stations (id, restaurant_id, name, position) values (:id, :restaurant, :name, :position)",
        [
            {"id": uuid7(), "restaurant": context.restaurant_id, "name": name, "position": position}
            for position, name in enumerate(USUAL_STATIONS)
        ],
    )


async def stations(context: Context) -> list[str]:
    rows = await context.tx.all("select name from kitchen.stations order by position")
    return [row.name for row in rows]


# Words of categories and dishes that say where something is made. The first station that fits counts.
MADE_AT = {
    "Drinks & sweets": r"drinks?|beverages?|juices?|shakes?|mocktails?|sodas?|teas?|chai|coffees?|lassi|water|sweets?|desserts?|ice creams?|mithai|kulfi|jamun|halwa",
    "Tandoor": r"tandoor|tandoori|tikka|kebabs?|kababs?|naans?|rotis?|kulchas?|parathas?|breads?",
    "Rice": r"rice|biryanis?|biriyanis?|pulao|pulav|khichdi",
}


def station_for(name: str, there: Sequence[str]) -> str:
    """A first guess for a dish that nobody has put at a station yet. The owner can change it on the dish."""
    for station, words in MADE_AT.items():
        # Tikka comes from the tandoor, but tikka masala is a curry.
        is_curry = station == "Tandoor" and re.search(r"(?i)masala|gravy|curry", name)
        if station in there and not is_curry and re.search(rf"(?i)\b({words})\b", name):
            return station
    return USUAL_STATION if USUAL_STATION in there else there[0]


# ---------- sending
async def send(
    context: Context,
    order_id: UUID,
    dishes: Sequence[Sent],
    *,
    day: date,
    kind: str,
    place: str,
    asked_by: str,
    serve: str | None,
    promised_at: datetime | None,
    kot: UUID | None = None,
) -> int:
    """The answer is the number of the KOT. Numbers run on without a gap at each outlet."""
    await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 6))", id=str(context.outlet))
    kot, same = kot or uuid7(), {"restaurant": context.restaurant_id}
    number: int = await context.tx.value(
        "insert into kitchen.kots (id, restaurant_id, outlet_id, number, business_day, kind, place, asked_by, serve,"
        " is_second, sent_by, promised_at, is_late) values (:id, :restaurant, :outlet,"
        " (select coalesce(max(number), 0) + 1 from kitchen.kots where outlet_id = :outlet),"
        " :day, :kind, :place, :asked_by, :serve, exists (select from kitchen.kots k join kitchen.kot_orders o on o.kot_id = k.id"
        " where o.order_id = :order and k.finished_at is null), :person, :promised, :late) returning number",
        **same, id=kot, outlet=context.outlet, day=day, kind=kind, place=place, asked_by=asked_by, serve=serve,
        order=order_id, person=context.person, promised=promised_at, late=now() - context.at > LATE_AFTER,
    )  # fmt: skip
    await context.tx.run(
        "insert into kitchen.kot_orders values (:restaurant, :kot, :order)", **same, kot=kot, order=order_id
    )
    await context.tx.run_each(
        "insert into kitchen.kot_lines (id, restaurant_id, kot_id, position, dish_id, code, name, station, quantity, details)"
        " values (:id, :restaurant, :kot, :position, :dish_id, :code, :name, :station, :quantity * 1000, :details)",
        [
            {**dish._asdict(), **same, "id": uuid7(), "kot": kot, "position": position}
            for position, dish in enumerate(dishes)
        ],
    )
    return number


async def told(context: Context, kots: Sequence[UUID]) -> None:
    """Someone told the kitchen about these, because the tickets could not reach it."""
    await context.tx.run(
        "update kitchen.kots set told_at = :at, is_late = false where id = any(:ids) and outlet_id = :outlet and told_at is null",
        at=context.at, ids=list(kots), outlet=context.outlet,
    )  # fmt: skip
    if len(await numbers_of(context, kots)) < len(set(kots)):
        raise not_found("This ticket")
    context.changed("kitchen")


# ---------- the screen
SHOWN = (
    "select k.*, p.name as changed_by_name,"
    " (select array_agg(o.order_id) from kitchen.kot_orders o where o.kot_id = k.id) as orders,"
    " (select jsonb_agg(jsonb_build_object('id', l.id, 'code', l.code, 'name', l.name, 'station', l.station,"
    "   'quantity', l.quantity / 1000, 'details', l.details, 'ready_at', round(extract(epoch from l.ready_at) * 1000),"
    "   'cancelled', l.cancelled_at is not null) order by l.position, l.cancelled_at)"
    "   from kitchen.kot_lines l where l.kot_id = k.id and l.seen_at is null) as lines"
    " from kitchen.kots k left join identity.people p on p.id = k.changed_by"
)


async def tickets(context: Context) -> list[Row[Any]]:
    """Those still open, and those finished in the last half hour, oldest first."""
    rows = await context.tx.all(
        f"{SHOWN} where k.outlet_id = :outlet and (k.finished_at is null or k.finished_at > :since) order by k.sent_at, k.number",
        outlet=context.outlet, since=datetime.now().astimezone() - FINISHED_SHOWS_FOR,
    )  # fmt: skip
    return [row for row in rows if row.lines]


async def ticket(context: Context, number: int) -> Row[Any] | None:
    row = await context.tx.one(
        f"{SHOWN} where k.outlet_id = :outlet and k.number = :number", outlet=context.outlet, number=number
    )
    return row if row and row.lines else None


async def ticket_by_id(context: Context, kot: UUID) -> Row[Any]:
    row = await context.tx.one(f"{SHOWN} where k.id = :id", id=kot)
    if row is None:
        raise not_found("This ticket")
    return row


async def numbers_of(context: Context, kots: Sequence[UUID]) -> dict[UUID, int]:
    rows = await context.tx.all("select id, number from kitchen.kots where id = any(:ids)", ids=list(kots))
    return {row.id: row.number for row in rows}


async def summary(context: Context, day: date) -> tuple[int, int]:
    """Tickets finished on a day, and how many minutes they took on average."""
    row = await context.tx.one(
        "select count(*) as done, coalesce(round(avg(extract(epoch from finished_at - sent_at)) / 60), 0) as minutes"
        " from kitchen.kots k where outlet_id = :outlet and business_day = :day and finished_at is not null"
        " and exists (select from kitchen.kot_lines l where l.kot_id = k.id and l.ready_at is not null)",
        outlet=context.outlet, day=day,
    )  # fmt: skip
    return (row.done, int(row.minutes)) if row else (0, 0)


async def waits(
    context: Context, first: date, last: date, zone: str, hours: tuple[int, int]
) -> dict[date, tuple[int, int]]:
    """For tables, between two hours of the clock: how many tickets each day had, and how many minutes one took."""
    rows = await context.tx.all(
        "select business_day as day, count(*) as tickets, round(avg(extract(epoch from finished_at - sent_at)) / 60)::integer as minutes"
        " from kitchen.kots where outlet_id = :outlet and business_day between :first and :last and kind = 'dine-in' and finished_at is not null"
        " and extract(hour from sent_at at time zone :zone) >= :from and extract(hour from sent_at at time zone :zone) < :to group by 1",
        **{"outlet": context.outlet_id, "first": first, "last": last, "zone": zone, "from": hours[0], "to": hours[1]},
    )  # fmt: skip
    return {row.day: (row.tickets, row.minutes) for row in rows}


async def minutes_by_dish(context: Context, first: date, last: date) -> Sequence[Row[Any]]:
    """How long the kitchen took for each dish, the slowest first: `name`, `times` and `minutes`."""
    return await context.tx.all(
        "select l.name, count(*) as times, round(avg(extract(epoch from l.ready_at - k.sent_at)) / 60)::integer as minutes"
        " from kitchen.kot_lines l join kitchen.kots k on k.id = l.kot_id where k.outlet_id = :outlet and k.business_day between :first and :last"
        " and l.ready_at is not null and l.cancelled_at is null group by 1 order by 3 desc, 2 desc, 1",
        outlet=context.outlet_id, first=first, last=last,
    )  # fmt: skip


# ---------- what cooks should keep in mind
async def notes(context: Context, today: date) -> Sequence[Row[Any]]:
    return await context.tx.all(
        "select id, note, dishes from kitchen.notes where outlet_id = :outlet and ended_at is null and ends_on >= :today order by created_at desc",
        outlet=context.outlet_id, today=today,
    )  # fmt: skip


async def add_note(context: Context, note: str, dishes: Sequence[str], ends_on: date) -> UUID:
    own = uuid7()
    await context.tx.run(
        "insert into kitchen.notes (id, restaurant_id, outlet_id, note, dishes, created_by, ends_on)"
        " values (:id, :restaurant, :outlet, :note, :dishes, :person, :ends)",
        id=own, restaurant=context.restaurant_id, outlet=context.outlet_id, note=note, dishes=list(dishes), person=context.person, ends=ends_on,
    )  # fmt: skip
    context.changed("kitchen")
    return own


async def end_note(context: Context, note: UUID) -> None:
    await context.tx.run("update kitchen.notes set ended_at = now() where id = :id and ended_at is null", id=note)
    context.changed("kitchen")


async def queue(context: Context) -> tuple[int, int]:
    """Tickets that are open, and how many minutes a ticket took lately."""
    row: Any = await context.tx.one(
        "select count(*) filter (where finished_at is null) as open,"
        " round(avg(extract(epoch from finished_at - sent_at)) filter (where finished_at > now() - interval '2 hours') / 60) as minutes"
        " from kitchen.kots where outlet_id = :outlet and sent_at > now() - interval '12 hours'",
        outlet=context.outlet,
    )  # fmt: skip
    return row.open, max(1, int(row.minutes)) if row.minutes is not None else USUAL_MINUTES


async def last_sent(context: Context, order_ids: Sequence[UUID]) -> datetime | None:
    at: datetime | None = await context.tx.value(
        "select max(k.sent_at) from kitchen.kots k join kitchen.kot_orders o on o.kot_id = k.id where o.order_id = any(:ids)",
        ids=list(order_ids),
    )
    return at


async def has_started(context: Context, order_id: UUID, since: datetime) -> bool:
    """Whether a dish of a ticket that went out since then is ready."""
    return bool(
        await context.tx.value(
            "select exists (select from kitchen.kot_lines l join kitchen.kots k on k.id = l.kot_id"
            " join kitchen.kot_orders o on o.kot_id = k.id where o.order_id = :order and k.sent_at >= :since and l.ready_at is not null)",
            order=order_id, since=since - timedelta(seconds=5),
        )
    )  # fmt: skip


# ---------- cooking
async def _lock(context: Context, numbers: Sequence[int]) -> dict[int, UUID]:
    rows = await context.tx.all(
        "select id, number from kitchen.kots where outlet_id = :outlet and number = any(:numbers) order by id for update",
        outlet=context.outlet, numbers=list(numbers),
    )  # fmt: skip
    if len(rows) < len(set(numbers)):
        raise not_found("This ticket")
    return {row.number: row.id for row in rows}


async def mark(context: Context, lines: Sequence[tuple[int, UUID]], at: datetime, *, ready: bool) -> list[Marked]:
    """A ticket finishes by itself once all its dishes are ready and every cancelled one was seen."""
    kots, marked = await _lock(context, [number for number, _ in lines]), []
    for number, kot in kots.items():
        rows = await context.tx.all(
            "update kitchen.kot_lines set ready_at = :at, ready_by = :person where kot_id = :kot and id = any(:ids)"
            " and cancelled_at is null returning dish_id",
            at=at if ready else None, person=context.person if ready else None, kot=kot,
            ids=[line for each, line in lines if each == number],
        )  # fmt: skip
        if ready:
            await _finish(context, kot, at)
        else:
            await context.tx.run("update kitchen.kots set finished_at = null where id = :id", id=kot)
        marked.append(Marked(await _orders_of(context, kot), {row.dish_id for row in rows}))
    return marked


async def _finish(context: Context, kot: UUID, at: datetime) -> None:
    await context.tx.run(
        "update kitchen.kots set finished_at = :at where id = :id and finished_at is null and not exists (select from"
        " kitchen.kot_lines where kot_id = :id and seen_at is null and (cancelled_at is not null or ready_at is null))",
        at=at, id=kot,
    )  # fmt: skip


async def _orders_of(context: Context, kot: UUID) -> list[UUID]:
    rows = await context.tx.all(
        "select order_id from kitchen.kot_orders where kot_id = :kot order by order_id", kot=kot
    )
    return [row.order_id for row in rows]


async def orders_of(context: Context, numbers: Sequence[int]) -> list[UUID]:
    rows = await context.tx.all(
        "select distinct o.order_id from kitchen.kot_orders o join kitchen.kots k on k.id = o.kot_id"
        " where k.outlet_id = :outlet and k.number = any(:numbers)",
        outlet=context.outlet, numbers=list(numbers),
    )  # fmt: skip
    return [row.order_id for row in rows]


async def reopen(context: Context, number: int, at: datetime) -> list[Marked]:
    """
    Puts a ticket back: the dishes that became ready last wait again. It may not be finished here, because someone
    cancelled a dish while "all ready" was still on its way.
    """
    kot = (await _lock(context, [number]))[number]
    rows = await context.tx.all(
        "select id from (select id, ready_at, max(ready_at) over () as last from kitchen.kot_lines"
        " where kot_id = :kot and cancelled_at is null) line where ready_at = last",
        kot=kot,
    )
    return await mark(context, [(number, row.id) for row in rows], at, ready=False) if rows else []


async def seen(context: Context, number: int, lines: Sequence[UUID], at: datetime) -> None:
    kot = (await _lock(context, [number]))[number]
    await context.tx.run(
        "update kitchen.kot_lines set seen_at = :at where kot_id = :kot and id = any(:ids) and cancelled_at is not null",
        at=at, kot=kot, ids=list(lines),
    )  # fmt: skip
    await _finish(context, kot, at)


async def still_waiting(context: Context, order_id: UUID) -> set[UUID]:
    """Dishes that the kitchen still has to finish for an order."""
    rows = await context.tx.all(
        "select distinct l.dish_id from kitchen.kot_lines l join kitchen.kots k on k.id = l.kot_id"
        " join kitchen.kot_orders o on o.kot_id = k.id where o.order_id = :order and k.finished_at is null"
        " and l.ready_at is null and l.cancelled_at is null",
        order=order_id,
    )
    return {row.dish_id for row in rows}


# ---------- changes that come from the bill
class Cancelled(NamedTuple):
    reason: str
    was_wasted: bool | None
    approval: UUID | None


async def cancel(context: Context, order_id: UUID, dish_id: UUID, details: str, quantity: int, why: Cancelled) -> None:
    """The newest tickets first, and dishes that are not cooked yet before ready ones."""
    rows = await context.tx.all(
        "select l.id, l.kot_id, l.quantity / 1000 as quantity from kitchen.kot_lines l join kitchen.kots k on k.id = l.kot_id"
        " join kitchen.kot_orders o on o.kot_id = k.id where o.order_id = :order and l.dish_id = :dish and l.cancelled_at is null"
        " order by k.finished_at is null desc, l.details = :details desc, l.ready_at is null desc, k.number desc for update of l, k",
        order=order_id, dish=dish_id, details=details,
    )  # fmt: skip
    left = quantity
    for row in rows:
        if left <= 0:
            break
        taken = min(left, row.quantity)
        line = row.id if taken == row.quantity else await _split_line(context, row.id, taken)
        await _mark_cancelled(context, [line], [row.kot_id], why)
        left -= taken


async def _split_line(context: Context, line: UUID, quantity: int) -> UUID:
    part = uuid7()
    await context.tx.run(
        "insert into kitchen.kot_lines (id, restaurant_id, kot_id, position, dish_id, code, name, station, quantity, details, ready_at, ready_by)"
        " select :part, restaurant_id, kot_id, position, dish_id, code, name, station, :quantity * 1000, details, ready_at, ready_by"
        " from kitchen.kot_lines where id = :line",
        part=part, quantity=quantity, line=line,
    )  # fmt: skip
    await context.tx.run(
        "update kitchen.kot_lines set quantity = quantity - :quantity * 1000 where id = :line",
        quantity=quantity,
        line=line,
    )
    return part


async def _mark_cancelled(context: Context, lines: Sequence[UUID], kots: Sequence[UUID], why: Cancelled) -> None:
    await context.tx.run(
        "update kitchen.kot_lines set cancelled_at = core.at(), cancelled_by = :person, cancel_reason = :reason,"
        " was_wasted = :wasted, approval_id = :approval where id = any(:ids)",
        person=context.person, reason=why.reason, wasted=why.was_wasted, approval=why.approval, ids=list(lines),
    )  # fmt: skip
    # The ticket says who changed it, and why.
    await context.tx.run(
        "update kitchen.kots set changed_at = core.at(), changed_by = :person, change_reason = :reason where id = any(:ids)",
        person=context.person, reason=why.reason, ids=list(kots),
    )  # fmt: skip


async def cancel_all(context: Context, order_id: UUID, why: Cancelled) -> None:
    rows = await context.tx.all(
        "select l.id, l.kot_id from kitchen.kot_lines l join kitchen.kots k on k.id = l.kot_id"
        " join kitchen.kot_orders o on o.kot_id = k.id where o.order_id = :order and k.finished_at is null"
        " and l.cancelled_at is null for update of l, k",
        order=order_id,
    )
    await _mark_cancelled(context, [row.id for row in rows], [row.kot_id for row in rows], why)


async def follow(context: Context, order_id: UUID, place: str, into: UUID | None = None) -> None:
    """Tickets go with the guests to another table, or to another bill."""
    await context.tx.run(
        "update kitchen.kots set place = :place where id in (select kot_id from kitchen.kot_orders where order_id = :order)",
        place=place, order=order_id,
    )  # fmt: skip
    if into:
        await share(context, order_id, into)
        await context.tx.run("delete from kitchen.kot_orders where order_id = :order", order=order_id)


async def share(context: Context, order_id: UUID, other: UUID) -> None:
    """After a split, both bills belong to the tickets."""
    await context.tx.run(
        "insert into kitchen.kot_orders select restaurant_id, kot_id, :other from kitchen.kot_orders where order_id = :order"
        " on conflict do nothing",
        other=other, order=order_id,
    )  # fmt: skip


async def was_sent(context: Context, order_id: UUID) -> bool:
    return bool(
        await context.tx.value("select exists (select from kitchen.kot_orders where order_id = :id)", id=order_id)
    )
