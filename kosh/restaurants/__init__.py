"""Restaurants, their outlets, and what the owner decided for them."""

from datetime import time
from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found, refused

SETUP_STEPS = ["restaurant", "menu", "tables", "devices", "staff"]


async def create(context: Context, name: str, city: str) -> tuple[UUID, UUID]:
    """An empty restaurant with one outlet, on a free trial. The transaction is inside it from here on."""
    restaurant, outlet = uuid7(), uuid7()
    await context.tx.enter_restaurant(restaurant)
    context.restaurant, context.outlet = restaurant, outlet
    await context.tx.run(
        "insert into restaurants.restaurants (id, name, city) values (:id, :name, :city)",
        id=restaurant, name=name, city=city,
    )  # fmt: skip
    await add_outlet(context, outlet, "")
    return restaurant, outlet


async def add_outlet(context: Context, outlet: UUID, name: str) -> None:
    same = {"outlet": outlet, "restaurant": context.restaurant_id}
    await context.tx.run(
        "insert into restaurants.outlets (id, restaurant_id, position, name) values (:outlet, :restaurant,"
        " (select coalesce(max(position), 0) + 1 from restaurants.outlets), :name)",
        **same, name=name,
    )  # fmt: skip
    await context.tx.run(
        "insert into restaurants.opening_hours (restaurant_id, outlet_id, position, days, opens, closes, last_pickup)"
        " values (:restaurant, :outlet, 1, 'Every day', :opens, :closes, :pickup)",
        **same, opens=time(12), closes=time(23), pickup=time(22, 30),
    )  # fmt: skip
    await context.tx.run(
        "insert into restaurants.outlet_settings (outlet_id, restaurant_id) values (:outlet, :restaurant)", **same
    )
    await context.tx.run(
        "insert into restaurants.bill_settings (outlet_id, restaurant_id) values (:outlet, :restaurant)", **same
    )
    await context.tx.run(
        "insert into restaurants.subscriptions (id, restaurant_id, outlet_id, plan, starts_on)"
        " values (:id, :restaurant, :outlet, 'trial', current_date)",
        **same, id=uuid7(),
    )  # fmt: skip


async def details(context: Context, outlet: UUID) -> Row[Any]:
    """The restaurant and one of its outlets."""
    row = await context.tx.one(
        "select r.name, r.city, r.gst_on_food, o.id as outlet_id, o.name as outlet, o.phone, o.address, o.fssai,"
        " o.without_gstin, coalesce(g.gstin, '') as gstin, o.time_zone"
        " from restaurants.outlets o join restaurants.restaurants r on r.id = o.restaurant_id"
        " left join restaurants.gst_registrations g on g.id = o.gst_registration_id"
        " where o.id = :outlet and o.archived_at is null",
        outlet=outlet,
    )
    if row is None:
        raise not_found("This outlet")
    return row


def charges_gst(row: Row[Any]) -> bool:
    """Without a GSTIN, and in the composition scheme, a restaurant may not add GST to its bills."""
    return bool(row.gstin) and not row.without_gstin and row.gst_on_food != "composition"


async def save_details(
    context: Context,
    outlet: UUID,
    *,
    name: str,
    outlet_name: str,
    gstin: str,
    without_gstin: bool,
    fssai: str,
    address: str,
    phone: str,
    gst_on_food: str,
) -> None:
    await context.tx.run(
        "update restaurants.restaurants set name = :name, gst_on_food = :gst, version = version + 1 where id = :id",
        name=name, gst=gst_on_food, id=context.restaurant_id,
    )  # fmt: skip
    registration = await _registration(context, gstin) if gstin else None
    await context.tx.run(
        "update restaurants.outlets set name = :name, phone = :phone, address = :address, fssai = :fssai,"
        " without_gstin = :without, gst_registration_id = :registration, version = version + 1 where id = :id",
        name=outlet_name, phone=phone, address=address, fssai=fssai, without=without_gstin, registration=registration,
        id=outlet,
    )  # fmt: skip


async def _registration(context: Context, gstin: str) -> UUID:
    registration: UUID = await context.tx.value(
        "insert into restaurants.gst_registrations (id, restaurant_id, gstin) values (:id, :restaurant, :gstin)"
        " on conflict (restaurant_id, gstin) do update set gstin = excluded.gstin returning id",
        id=uuid7(), restaurant=context.restaurant_id, gstin=gstin,
    )  # fmt: skip
    return registration


# ---------- outlets
async def outlets(context: Context) -> list[tuple[UUID, str]]:
    """In the order they were added. One without a name goes by the restaurant's name."""
    rows = await context.tx.all(
        "select o.id, coalesce(nullif(o.name, ''), r.name) as name from restaurants.outlets o"
        " join restaurants.restaurants r on r.id = o.restaurant_id where o.archived_at is null order by o.position"
    )
    return [(row.id, row.name) for row in rows]


async def first_outlet(context: Context) -> UUID:
    """Setting up is about the first outlet."""
    outlet: UUID | None = await context.tx.value(
        "select id from restaurants.outlets where archived_at is null order by position limit 1"
    )
    if outlet is None:
        raise not_found("The outlet")
    return outlet


async def counter_settings(context: Context, outlet: UUID) -> Row[Any]:
    row = await context.tx.one(
        "select s.ways_to_pay, s.later_limit, s.discount_limit, s.z_report_to, b.service_charge"
        " from restaurants.outlet_settings s join restaurants.bill_settings b using (outlet_id) where s.outlet_id = :outlet",
        outlet=outlet,
    )
    if row is None:
        raise not_found("This outlet")
    return row


# ---------- setup
async def steps_done(context: Context) -> list[str]:
    rows = await context.tx.all("select step from restaurants.setup_steps")
    done = {row.step for row in rows}
    return [step for step in SETUP_STEPS if step in done]


async def finish_step(context: Context, step: str) -> None:
    if step not in SETUP_STEPS:
        raise refused("There is no such step.")
    await context.tx.run(
        "insert into restaurants.setup_steps (restaurant_id, step) values (:id, :step) on conflict do nothing",
        id=context.restaurant_id, step=step,
    )  # fmt: skip
