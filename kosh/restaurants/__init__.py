"""Restaurants, their outlets, and what the owner decided for them."""

import re
import string
from datetime import datetime, time
from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.problems import not_found, refused

SETUP_STEPS = ["restaurant", "menu", "tables", "devices", "staff", "payments"]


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
    await _give_page(context, outlet)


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


async def for_bills(context: Context, outlet: UUID) -> Row[Any]:
    """What a bill needs to know: who sells, how it is numbered and rounded, and when the day ends."""
    find = (
        "select r.name, r.city, r.gst_on_food, o.name as outlet, o.phone, o.address, o.fssai, o.without_gstin, o.time_zone, o.day_ends_at, o.google_link,"
        " coalesce(g.gstin, '') as gstin, coalesce(g.legal_name, '') as legal_name, b.prefix, b.rounding, b.paper, b.hindi,"
        " b.upi_qr, b.customer, b.service_charge, b.kitchen_prices, b.message, s.upi_id, s.ways_to_pay, s.opening_cash,"
        " s.later_limit, s.discount_limit, s.z_report_to, s.accountant_mobile"
        " from restaurants.outlets o join restaurants.restaurants r on r.id = o.restaurant_id"
        " join restaurants.bill_settings b on b.outlet_id = o.id join restaurants.outlet_settings s on s.outlet_id = o.id"
        " left join restaurants.gst_registrations g on g.id = o.gst_registration_id where o.id = :outlet"
    )
    row = await context.tx.one(find, outlet=outlet)
    if row is None:
        raise not_found("This outlet")
    if row.prefix:
        return row
    await _fill_in_prefix(context, outlet, f"{row.name} {row.outlet}")
    return await for_bills(context, outlet)


async def _fill_in_prefix(context: Context, outlet: UUID, name: str) -> None:
    """Two outlets may share a GSTIN, so each needs its own beginning for its bill numbers."""
    await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 7))", id=str(context.restaurant_id))
    taken = {row.prefix.split("/")[0] for row in await context.tx.all("select prefix from restaurants.bill_settings")}
    letters = [word[0] for word in re.findall("[A-Z]+", name.upper())] or ["K"]
    first = letters[0]
    choices = [first + second for second in [*letters[1:], *string.ascii_uppercase]]
    prefix = next(choice for choice in choices if choice not in taken)
    # Kosh moves the year on by itself.
    await context.tx.run(
        "update restaurants.bill_settings set prefix = :prefix where outlet_id = :outlet and prefix = ''",
        prefix=f"{prefix}/26-27/", outlet=outlet,
    )  # fmt: skip


async def hours(context: Context, outlet: UUID) -> list[tuple[time, time]]:
    """When it opens and closes. A closing time before the opening time is after midnight."""
    rows = await context.tx.all(
        "select opens, closes from restaurants.opening_hours where outlet_id = :outlet", outlet=outlet
    )
    return [(row.opens, row.closes) for row in rows]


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
        "update restaurants.restaurants set name = :name where id = :id", name=name, id=context.restaurant_id
    )
    await save_gst(context, gst_on_food)
    await save_place(
        context, outlet, name=outlet_name, gstin=gstin, without_gstin=without_gstin, fssai=fssai, address=address, phone=phone
    )  # fmt: skip


async def save_gst(context: Context, on_food: str) -> None:
    await context.tx.run(
        "update restaurants.restaurants set gst_on_food = :gst, version = version + 1 where id = :id",
        gst=on_food, id=context.restaurant_id,
    )  # fmt: skip


async def save_place(
    context: Context,
    outlet: UUID,
    *,
    name: str,
    gstin: str,
    without_gstin: bool,
    fssai: str,
    address: str,
    phone: str,
) -> None:
    registration = await _registration(context, gstin) if gstin else None
    await context.tx.run(
        "update restaurants.outlets set name = :name, phone = :phone, address = :address, fssai = :fssai,"
        " without_gstin = :without, gst_registration_id = :registration, version = version + 1 where id = :id",
        name=name, phone=phone, address=address, fssai=fssai, without=without_gstin, registration=registration, id=outlet,
    )  # fmt: skip
    await _give_page(context, outlet)


async def _give_page(context: Context, outlet: UUID) -> None:
    """The name of its pickup page, once the outlet has a name of its own. It never changes after that."""
    await context.tx.run("select restaurants.give_page(:outlet)", outlet=outlet)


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


async def online_settings(context: Context, outlet: UUID) -> Row[Any]:
    """What guests need to know about ordering and paying on their own phones."""
    row = await context.tx.one(
        "select s.ways_to_pay, s.online_charge, s.online_paused_at, o.google_link from restaurants.outlet_settings s"
        " join restaurants.outlets o on o.id = s.outlet_id where s.outlet_id = :outlet",
        outlet=outlet,
    )
    if row is None:
        raise not_found("This outlet")
    return row


async def pause_online_orders(context: Context, outlet: UUID, at: datetime | None) -> None:
    await context.tx.run(
        "update restaurants.outlet_settings set online_paused_at = :at where outlet_id = :outlet", outlet=outlet, at=at
    )


async def page_of(context: Context, outlet: UUID) -> str | None:
    page: str | None = await context.tx.value("select page from restaurants.outlets where id = :id", id=outlet)
    return page


async def outlet_of_page(context: Context, page: str) -> UUID | None:
    found: UUID | None = await context.tx.value("select restaurants.outlet_of_page(:page)", page=page)
    return found


async def enter_public(context: Context, outlet: UUID) -> bool:
    """For a pickup page. Anyone may look at its menu."""
    found = await context.tx.value("select restaurants.enter_by_outlet(:outlet)", outlet=outlet)
    if found is None:
        return False
    context.restaurant = UUID(await context.tx.value("select current_setting('kosh.restaurant')"))
    context.outlet = found
    return True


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
