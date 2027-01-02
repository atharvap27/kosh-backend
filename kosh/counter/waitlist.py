"""Who of the guests at the door gets which table, and when. Our own code decides this, so it is there at once.

It looks at how long guests usually stay here and at what happens at each table now. The person at the door has the
last word: they can give any free table to anyone.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from kosh import billing, cash, customers, floor, orders
from kosh.core.context import Context
from kosh.counter import Here, bills, here
from kosh.floor import waitlist
from kosh.orders import Order, Stay

LOOK_BACK = timedelta(days=90)
# With fewer meals, Kosh looks at more of them, and in the end at these minutes.
ENOUGH = 5
USUAL_STAY, USUAL_PAYING = 60, 10
# However long they have been there: they still eat, they have everything, or the bill is on the table.
STILL_EATING, ALMOST_DONE, PAYING = 20, 10, 2
# An empty chair counts like so many minutes more, so that two people do not take a table for six.
EMPTY_CHAIR = 2
# A bigger group waits at least so much longer without this table. Then a smaller one leaves it alone.
WORTH_KEEPING = 15


@dataclass(frozen=True)
class Group:
    id: UUID
    name: str
    guests: int
    came_at: datetime
    mobile: str = ""
    note: str = ""


@dataclass(frozen=True)
class Spot:
    table: str
    seats: int
    state: Literal["free", "eating", "paying"] = "free"
    # Until it is free.
    minutes: float = 0


@dataclass(frozen=True)
class Plan:
    # Empty if no table is big enough.
    table: str | None
    minutes: float = 0
    # If it is free now: why they get it, although others came before them or could use it.
    why: str = ""


@dataclass(frozen=True)
class Waitlist:
    groups: list[Group]
    spots: list[Spot]
    plans: dict[UUID, Plan]
    # How long the next group would wait, by its size: first 1 guest, then 2, up to the biggest table.
    next_group: list[float]


def people(count: int) -> str:
    return "1 person" if count == 1 else f"{count} people"


# ---------- plain rules
def plan(
    groups: Sequence[Group], spots: Sequence[Spot], stay: Callable[[int], float]
) -> tuple[dict[UUID, Plan], list[float]]:
    """Whoever came first chooses first: the table that is free soonest, and the smallest of those."""
    seats = {spot.table: spot.seats for spot in spots}
    free_in = {spot.table: spot.minutes for spot in spots}

    def best(guests: int, later: str | None = None, by: float = 0) -> tuple[float, str | None]:
        """What waiting for the best table costs, and which one it is. `later` is free only `by` minutes later."""
        fitting = (
            (minutes + (by if table == later else 0) + EMPTY_CHAIR * (seats[table] - guests), table)
            for table, minutes in free_in.items()
            if seats[table] >= guests
        )
        return min(fitting, key=lambda each: each[0], default=(float("inf"), None))

    def needs_it_more(group: Group, others: Sequence[Group]) -> Group | None:
        """A bigger group that would wait much longer if this one took the table."""
        cost, table = best(group.guests)
        for other in others:
            their_cost, their_table = best(other.guests)
            if other.guests > group.guests and table and their_table == table:
                they_wait = best(other.guests, table, stay(group.guests))[0] - their_cost
                we_wait = best(group.guests, table, stay(other.guests))[0] - cost
                if they_wait - we_wait >= WORTH_KEEPING:
                    return other
        return None

    plans: dict[UUID, Plan] = {}
    left = list(groups)
    while left:
        group = left[0]
        while bigger := needs_it_more(group, left):
            group = bigger
        left.remove(group)
        _, table = best(group.guests)
        plans[group.id] = Plan(table, free_in[table]) if table else Plan(None)
        if table:
            free_in[table] += stay(group.guests)
    for place, group in enumerate(groups):
        table = plans[group.id].table
        if table and not plans[group.id].minutes:
            plans[group.id] = Plan(table, 0, _why(group, table, groups[:place], plans, seats))
    sizes = range(1, max(seats.values(), default=0) + 1)
    return plans, [min(free_in[table] for table in seats if seats[table] >= guests) for guests in sizes]


def _why(group: Group, table: str, before: Sequence[Group], plans: Mapping[UUID, Plan], seats: Mapping[str, int]) -> str:  # fmt: skip
    for other in before:
        theirs = plans[other.id]
        if theirs.table and not theirs.minutes:
            continue
        if other.guests > seats[table]:
            return f"{other.name} has waited longer, but {people(other.guests)} do not fit at {table}."
        return f"{other.name} has waited longer. {theirs.table} is planned for them."
    return "Everyone who waited longer has a table." if before else f"{group.name} has waited longest."


def minutes_left(order: Order, printed_at: datetime | None, at: datetime, stay: float, paying: float) -> float:
    def since(then: datetime) -> float:
        return (at - then).total_seconds() / 60

    asked_at = min((each for each in (order.asked_at, printed_at) if each), default=None)
    if asked_at:
        return max(paying - since(asked_at), PAYING)
    has_all = bool(order.lines) and all(line.kitchen == "served" for line in order.lines)
    return max(stay - since(order.opened_at), ALMOST_DONE if has_all else STILL_EATING)


# ---------- this outlet now
async def _stays(context: Context, place: Here) -> Callable[[int], float]:
    known = await orders.usual_stays(context, place.day - LOOK_BACK, place.zone, place.at)
    nothing = (Stay(0, 0), Stay(0, 0))
    usual = {
        size: next((each.minutes for each in known.get(size, nothing) if each.times >= ENOUGH), USUAL_STAY)
        for size in range(3)
    }
    return lambda guests: usual[0 if guests < 3 else 1 if guests < 5 else 2]


async def _spots(context: Context, place: Here, stay: Callable[[int], float]) -> list[Spot]:
    tables = await floor.tables(context, place.outlet)
    taken: dict[UUID, list[Order]] = {}
    for order in await orders.open_orders(context, place.outlet):
        if order.table_id:
            taken.setdefault(order.table_id, []).append(order)
    printed = await billing.current_bills(context, [order.id for each in taken.values() for order in each])
    known = await orders.usual_paying(context, place.day - LOOK_BACK)
    paying = known.minutes if known.times >= ENOUGH else USUAL_PAYING
    spots = []
    for table in tables:
        parts = taken.get(table.id)
        if not parts:
            spots.append(Spot(table.name, table.seats))
            continue
        issued = {part.id: bill.issued_at for part in parts if (bill := printed.get(part.id))}
        minutes = max(minutes_left(part, issued.get(part.id), place.at, stay(part.guests), paying) for part in parts)
        pays = all(part.asked_at or part.id in issued for part in parts)
        spots.append(Spot(table.name, table.seats, "paying" if pays else "eating", minutes))
    return spots


async def now(context: Context) -> Waitlist:
    place = await here(context)
    since = cash.start_of(place.opening_day, place.zone, place.day_ends)
    groups = [
        Group(row.id, row.name, row.guests, row.came_at, row.mobile, row.note)
        for row in await waitlist.waiting(context, since)
    ]
    stay = await _stays(context, place)
    spots = await _spots(context, place, stay)
    return Waitlist(groups, spots, *plan(groups, spots, stay))


async def seat(context: Context, group_id: UUID, order_id: UUID, table: str) -> None:
    """Like seating guests who did not wait. Someone with a number is a customer from now on."""
    group = await waitlist.lock(context, group_id)
    customer = await customers.add(context, group.mobile, group.name) if group.mobile else None
    if customer:
        context.changed("customers")
    await bills.seat(context, order_id, table, group.guests, None, customer.id if customer else None)
    await waitlist.seated(context, group_id, order_id)


async def leave(context: Context, group_id: UUID, *, came_back: bool) -> None:
    await waitlist.lock(context, group_id)
    await (waitlist.came_back if came_back else waitlist.left)(context, group_id)
