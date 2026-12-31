"""Loads Tadka House, the sample restaurant of the front end, from tadka.json. Loading it again changes nothing,
except that a restaurant from an older Kosh gets the customers, past sales, store and attendance that it does not have yet.

`pnpm --filter @kosh/shared demo` in kosh-frontend writes tadka.json from the sample files.
"""

import json
from datetime import date, time
from pathlib import Path
from typing import Any
from uuid import UUID

from kosh import floor, menu, restaurants
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.customers.people import birthday
from kosh.demo import regulars
from kosh.demo.guests import load_guests
from kosh.demo.history import load_history
from kosh.demo.ids import demo_id
from kosh.demo.store import load_store
from kosh.demo.team import load_team
from kosh.identity import owners, people
from kosh.kitchen import add_usual_stations
from kosh.settings import Settings


async def load(settings: Settings, *, with_history: bool = True) -> str:
    data = json.loads(Path(__file__).with_name("tadka.json").read_text(encoding="utf-8"))
    database = Database(settings.database_url.get_secret_value(), connections=0)
    try:
        async with database.transaction(demo_id("restaurant")) as tx:
            context = Context(tx, restaurant=demo_id("restaurant"))
            is_new = not await tx.value("select 1 from restaurants.restaurants")
            if is_new:
                await _load(context, data, settings.demo_owner_mobile)
            await _load_customers(context, data)
            if with_history:
                await load_history(context)
                await load_guests(context)
            await load_store(context, data)
            await load_team(context, data)
            if not is_new:
                return "The demo restaurant is already there."
    finally:
        await database.close()
    return "The demo restaurant Tadka House is ready."


async def _load(context: Context, data: dict[str, Any], owner_mobile: str) -> None:
    tx, restaurant = context.tx, context.restaurant_id
    await tx.run(
        "insert into restaurants.restaurants (id, name, city) values (:id, :name, :city)",
        id=restaurant, name=data["name"], city=data["city"],
    )  # fmt: skip
    found = await owners.restaurant_of(context, owner_mobile)
    await owners.add_owner(context, data["owner"], owner_mobile, found[0] if found else None)
    await people.add_usual_roles(context)
    await menu.add_usual_taxes(context)
    await add_usual_stations(context)
    for outlet in data["outlets"]:
        await _load_outlet(context, outlet)
    await _load_menu(context, data)
    for step in restaurants.SETUP_STEPS:
        await restaurants.finish_step(context, step)


async def _load_outlet(context: Context, outlet: dict[str, Any]) -> None:
    tx, outlet_id = context.tx, demo_id("outlet", outlet["id"])
    await restaurants.add_outlet(context, outlet_id, outlet["name"])
    details = {name: outlet[name] for name in ("gstin", "fssai", "address", "phone")}
    name = await tx.value("select name from restaurants.restaurants")
    await restaurants.save_details(
        context, outlet_id, name=name, outlet_name=outlet["name"], without_gstin=False, gst_on_food="5", **details
    )
    await tx.run("delete from restaurants.opening_hours where outlet_id = :id", id=outlet_id)
    await tx.run_each(
        "insert into restaurants.opening_hours (restaurant_id, outlet_id, position, days, opens, closes, last_pickup)"
        " values (:restaurant, :outlet, :position, :days, :opens, :closes, :pickup)",
        [
            {
                "restaurant": context.restaurant_id, "outlet": outlet_id, "position": position, "days": row["days"],
                **{each: time.fromisoformat(row[each]) for each in ("opens", "closes", "pickup")},
            }
            for position, row in enumerate(outlet["hours"], 1)
        ],
    )  # fmt: skip
    await tx.run(
        "update restaurants.outlet_settings set ways_to_pay = :ways, upi_id = :upi, opening_cash = :cash,"
        " z_report_to = :z where outlet_id = :id",
        ways=outlet["ways"], upi=outlet["upiId"], cash=outlet["openingCash"], z=outlet["zReportTo"], id=outlet_id,
    )  # fmt: skip
    await tx.run(
        "update restaurants.bill_settings set prefix = :prefix where outlet_id = :id",
        prefix=outlet["prefix"],
        id=outlet_id,
    )
    for person in outlet["staff"]:
        await people.save_person(
            context,
            demo_id("person", person["id"]),
            outlet_id,
            person["name"],
            person["role"],
            person["mobile"],
            person["pin"],
        )
    areas = [
        floor.Area(demo_id("area", outlet["id"], area["letter"]), area["name"], area["letter"], len(area["seats"]))
        for area in outlet["areas"]
    ]
    await floor.save_areas(context, outlet_id, areas)
    await tx.run_each(
        "update floor.tables set seats = :seats where outlet_id = :outlet and name = :name",
        [
            {"outlet": outlet_id, "name": f"{area['letter']}{number}", "seats": seats}
            for area in outlet["areas"]
            for number, seats in enumerate(area["seats"], 1)
        ],
    )


async def _load_customers(context: Context, data: dict[str, Any]) -> None:
    tx, restaurant, loyalty = context.tx, context.restaurant_id, data["loyalty"]
    await tx.run(
        "insert into customers.loyalty_programs (restaurant_id, is_on, paise_for_point, points_for_rupee, least_points)"
        " values (:restaurant, :on, :paise, :points, :least) on conflict do nothing",
        restaurant=restaurant, on=loyalty["on"], paise=loyalty["rupeesForPoint"] * 100,
        points=loyalty["pointsForRupee"], least=loyalty["leastPoints"],
    )  # fmt: skip
    customers = [
        {
            **each,
            "id": demo_id("customer", each["mobile"]), "entry": demo_id("points", each["mobile"]), "consent": demo_id("consent", each["mobile"]),
            "restaurant": restaurant, "since": date.fromisoformat(each["since"]),
            **dict(zip(("day", "month"), birthday(each["birthday"] or "") or (None, None), strict=True)),
        }
        for each in [*data["customers"], *regulars.customers(await tx.value("select current_date"))]
    ]  # fmt: skip
    # Someone may have saved the same mobile number before.
    new = {
        row.id
        for each in customers
        for row in await tx.all(
            "insert into customers.customers (id, restaurant_id, mobile, name, note, visits, last_visit_at, birth_day, birth_month, created_at)"
            " values (:id, :restaurant, :mobile, :name, :note, :visits, now() - make_interval(days => :daysAgo), :day, :month,"
            " least(cast(:since as date), current_date)) on conflict do nothing returning id",
            **each,
        )
    }
    added = [each for each in customers if each["id"] in new]
    await tx.run_each(
        "insert into customers.points_entries (id, restaurant_id, customer_id, points, kind)"
        " values (:entry, :restaurant, :id, :points, 'correction')",
        added,
    )
    await tx.run_each(
        "insert into customers.consents (id, restaurant_id, customer_id, source) values (:consent, :restaurant, :id, 'demo')",
        [each for each in added if each["agreed"]],
    )


async def _load_menu(context: Context, data: dict[str, Any]) -> None:
    tx, restaurant = context.tx, context.restaurant_id
    await tx.run_each(
        "insert into menu.categories (id, restaurant_id, name, name_hindi, position, tax_profile_id)"
        " select :id, restaurant_id, :name, :hindi, :position, id from menu.tax_profiles where name = :gst",
        [
            {"id": demo_id("category", each["name"]), "position": position, **each}
            for position, each in enumerate(data["categories"], 1)
        ],
    )
    # Each add-on is a group of its own. Groups with a choice come later.
    groups = [
        {**each, "id": demo_id("add-on", each["id"]), "restaurant": restaurant, "group": demo_id("group", each["id"]), "position": position}
        for position, each in enumerate(data["addOns"], 1)
    ]  # fmt: skip
    await tx.run_each(
        "insert into menu.add_on_groups (id, restaurant_id, name, position, most) values (:group, :restaurant, :name, :position, 1)",
        groups,
    )
    await tx.run_each(
        "insert into menu.add_ons (id, restaurant_id, group_id, name, name_hindi, price, position)"
        " values (:id, :restaurant, :group, :name, :hindi, :price, 1)",
        groups,
    )
    dishes = [{**dish, "id": demo_id("dish", dish["code"]), "restaurant": restaurant} for dish in data["dishes"]]
    await tx.run_each(
        "insert into menu.dishes (id, restaurant_id, code, letters, name, name_hindi, description, description_hindi,"
        " category_id, station_id, tax_profile_id, food, sold_on, is_popular)"
        " values (:id, :restaurant, :code, :letters, :name, :hindi, :description, :descriptionHindi,"
        " (select id from menu.categories where name = :category), (select id from kitchen.stations where name = :station),"
        " (select id from menu.tax_profiles where name = :gst), :food, :soldOn, :popular)",
        dishes,
    )
    sizes, prices, not_sold, groups_of = [], [], [], []
    for dish in dishes:
        prices += _prices(dish, None, dish)
        for position, size in enumerate(dish["sizes"], 1):
            size_id = demo_id("size", dish["code"], size["name"])
            sizes.append({"id": size_id, "restaurant": restaurant, "dish": dish["id"], "position": position, **size})
            prices += _prices(dish, size_id, size)
        not_sold += [
            {"dish": dish["id"], "outlet": demo_id("outlet", each), "restaurant": restaurant} for each in dish["notAt"]
        ]
        groups_of += [
            {"dish": dish["id"], "group": demo_id("group", each), "restaurant": restaurant} for each in dish["addOns"]
        ]
    await tx.run_each(
        "insert into menu.dish_sizes (id, restaurant_id, dish_id, name, name_hindi, position)"
        " values (:id, :restaurant, :dish, :name, :hindi, :position)",
        sizes,
    )
    await tx.run_each(
        "insert into menu.dish_prices (id, restaurant_id, dish_id, size_id, outlet_id, price)"
        " values (:id, :restaurant, :dish, :size, :outlet, :price)",
        prices,
    )
    await tx.run_each(
        "insert into menu.dish_outlets (restaurant_id, dish_id, outlet_id, is_sold) values (:restaurant, :dish, :outlet, false)",
        not_sold,
    )
    await tx.run_each(
        "insert into menu.dish_add_on_groups (restaurant_id, dish_id, group_id) values (:restaurant, :dish, :group)",
        groups_of,
    )


def _prices(dish: dict[str, Any], size: UUID | None, priced: dict[str, Any]) -> list[dict[str, Any]]:
    """The usual price, and the price at each outlet that has its own."""
    places = [(None, priced["price"])] + [
        (demo_id("outlet", outlet), price) for outlet, price in priced["otherPrices"].items()
    ]
    return [
        {"id": demo_id("price", dish["code"], size, outlet), "restaurant": dish["restaurant"], "dish": dish["id"], "size": size, "outlet": outlet, "price": price}
        for outlet, price in places
    ]  # fmt: skip
