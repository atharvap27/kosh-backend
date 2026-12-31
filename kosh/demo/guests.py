"""How the last weeks felt at the sample restaurant: how long the kitchen took, how long guests waited to pay, and what they wrote.

There is something to find in it. On Friday and Saturday evenings the tandoor cannot keep up, so naans come late and cold.
Biryani guests miss onions and lemon, single guests ask for a small thali, and the bill takes long on busy evenings.
"""

import random
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import uuid7

from kosh import restaurants
from kosh.core.context import Context
from kosh.counter import here
from kosh.demo.history import insert_many, plan_as_usual, plan_for_many
from kosh.demo.regulars import SAID

WEEKS = 8
BREAD = {"Tandoori Roti", "Butter Naan", "Garlic Naan", "Lachha Paratha", "Aloo Kulcha", "Missi Roti"}
RICE = {"Veg Biryani", "Chicken Biryani", "Mutton Biryani"}
MAINS = {"Dal Makhani", "Dal Tadka", "Paneer Butter Masala", "Palak Paneer", "Chole Masala", "Aloo Gobi"}
BUSY_DAYS, EVENING_FROM = (4, 5), 19 * 60
RATED, WROTE = 0.09, 0.55
HAPPY = [
    "Dal makhani was very good.", "Friendly staff, thank you!", "Best butter chicken in Koregaon Park.", "Nice food and quick service.", "Kids loved the kulfi.",
    "Good as always.", "Paneer tikka was soft and smoky.", "",
]  # fmt: skip
COLD = [
    "Naan came cold, had to ask for a fresh one.", "Naans were cold and hard by the time the curry came.", "Food was tasty but the garlic naan was not hot at all.",
    "Rotis came ten minutes after the curry, and cold.",
]  # fmt: skip
NO_ONION = [
    "Biryani was good, but no onion, lemon or raita with it.", "Please give raita and some salad with the biryani.", "Other places give salad with biryani. Here we had to ask.",
]  # fmt: skip
THALI = [
    "Was alone and wanted a small thali. Full dal and full sabzi is too much for one person.", "A veg thali for lunch would be great.", "Portions are too big if you eat alone. No thali on the menu?",
]  # fmt: skip
SLOW_BILL = ["Asked for the bill three times.", "Food was nice, but we waited very long to pay.", "Getting the bill took forever."]  # fmt: skip


async def load_guests(context: Context) -> None:
    """Once, for the bills of the old till."""
    for outlet, _ in await restaurants.outlets(context):
        own = replace(context, outlet=outlet)
        # Kitchen tickets that somebody really wrote come after these, so they stay as they are.
        if not await own.tx.value("select 1 from kitchen.kots where outlet_id = :id", id=own.outlet):
            await _load(own)


async def _load(context: Context) -> None:
    place = await here(context)
    await plan_for_many(context.tx)
    orders = await context.tx.all(
        "select o.id, o.business_day, o.kind, o.opened_at, o.closed_at, o.guests, coalesce(t.name, o.token, '') as place, b.served_by, c.mobile,"
        " (extract(hour from b.finished_at at time zone :zone) * 60 + extract(minute from b.finished_at at time zone :zone))::integer as minute,"
        " (select jsonb_agg(jsonb_build_array(l.dish_id, l.code, l.name, l.station, l.quantity) order by l.position) from orders.order_lines l where l.order_id = o.id) as dishes"
        " from orders.orders o join billing.bills b on b.order_id = o.id left join floor.tables t on t.id = o.table_id left join customers.customers c on c.id = o.customer_id"
        " where o.outlet_id = :outlet and o.device_id in (select id from identity.devices where name = 'Old till') and o.business_day >= :first and b.state = 'paid'"
        " order by o.opened_at, o.id",
        outlet=context.outlet, first=place.opening_day - timedelta(weeks=WEEKS), zone=place.zone,
    )  # fmt: skip
    chance = random.Random(str(context.outlet))  # noqa: S311 - always the same sample
    tickets: list[dict[str, Any]] = []
    lines: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    ratings: list[dict[str, Any]] = []
    asked: list[dict[str, Any]] = []
    last_visits = {order.mobile: order.id for order in orders if order.mobile in SAID}
    for number, order in enumerate(orders, 1):
        busy = order.business_day.weekday() in BUSY_DAYS and order.minute >= EVENING_FROM
        kot, sent = uuid7(), order.opened_at + timedelta(minutes=5)
        same = {"restaurant_id": context.restaurant_id, "outlet_id": context.outlet_id}
        latest = sent
        names = {name for _, _, name, _, _ in order.dishes}
        for position, (dish, code, name, station, quantity) in enumerate(order.dishes, 1):
            minutes = chance.gauss(9 if name in BREAD else 14, 2) * (2.1 if busy and name in BREAD else 1.1 if busy else 1)  # fmt: skip
            ready = sent + timedelta(minutes=max(3, minutes))
            latest = max(latest, ready)
            lines.append({
                "id": uuid7(), "restaurant_id": context.restaurant_id, "kot_id": kot, "position": position, "dish_id": dish, "code": code, "name": name,
                "station": station, "quantity": quantity // 1000, "details": "", "ready_at": ready,
            })  # fmt: skip
        tickets.append({
            **same, "id": kot, "number": number, "business_day": order.business_day, "kind": order.kind, "place": order.place or "-",
            "asked_by": order.served_by, "is_second": False, "sent_at": sent, "finished_at": latest, "is_late": False,
        })  # fmt: skip
        links.append({"restaurant_id": context.restaurant_id, "kot_id": kot, "order_id": order.id})
        said = SAID.get(order.mobile) if last_visits.get(order.mobile) == order.id else None
        if order.kind != "dine-in" and not said:
            continue
        slow = max(1, round(chance.gauss(11 if busy else 4, 2)))
        asked.append({"id": order.id, "at": order.closed_at - timedelta(minutes=slow)})
        if chance.random() > RATED * (1.6 if busy else 1) and not said:
            continue
        stars, reasons, words = said or _rating(chance, names, busy=busy, guests=order.guests or 2)
        ratings.append({
            **same, "order_id": order.id, "stars": stars, "reasons": reasons, "words": words if chance.random() < WROTE or stars < 4 else "",
            "business_day": order.business_day, "at": order.closed_at + timedelta(minutes=6), "is_public": True, "shows_name": False,
        })  # fmt: skip
    await insert_many(context.tx, "kitchen.kots", tickets)
    await insert_many(context.tx, "kitchen.kot_orders", links)
    await insert_many(context.tx, "kitchen.kot_lines", lines)
    await insert_many(context.tx, "customers.feedback", ratings)
    await context.tx.run_each("update orders.orders set asked_at = :at where id = :id", asked)
    await plan_as_usual(context.tx)


def _rating(chance: random.Random, names: set[str], *, busy: bool, guests: int) -> tuple[int, list[str], str]:
    if busy and names & BREAD and chance.random() < 0.6:
        return chance.choice([2, 3, 3]), ["cold"], chance.choice(COLD)
    if busy and chance.random() < 0.35:
        return 3, ["waited"], chance.choice(SLOW_BILL)
    if names & RICE and chance.random() < 0.3:
        return chance.choice([3, 4]), [], chance.choice(NO_ONION)
    if guests == 1 and names & MAINS and chance.random() < 0.5:
        return 4, [], chance.choice(THALI)
    return chance.choice([4, 5, 5, 5]), [], chance.choice(HAPPY)
