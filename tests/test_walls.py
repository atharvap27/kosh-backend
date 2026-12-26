"""Restaurant A cannot reach anything of restaurant B: not through the API, and not even with SQL that forgets to ask."""

import uuid

import pytest
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy.exc import DBAPIError, ProgrammingError

OURS = ("core", "restaurants", "identity", "kitchen", "menu", "floor", "messaging")
# Tables without a restaurant, and why.
WITHOUT_RESTAURANT = {
    "restaurants.plans": "the same for everyone",
    "identity.rights": "the same for everyone",
    "identity.users": "one person may own two restaurants; has its own wall",
    "identity.sign_in_codes": "before the restaurant is known",
}


async def test_every_table_is_behind_the_wall(database):
    async with database.transaction() as tx:
        tables = await tx.all(
            "select n.nspname || '.' || c.relname as name, c.relrowsecurity and c.relforcerowsecurity as walled, c.oid,"
            " exists (select from pg_attribute a where a.attrelid = c.oid and a.attname = 'restaurant_id') as has_restaurant,"
            " pg_get_userbyid(c.relowner) as owner"
            " from pg_class c join pg_namespace n on n.oid = c.relnamespace where c.relkind in ('r', 'p') and n.nspname = any(:ours)",
            ours=list(OURS),
        )
        role = await tx.one("select rolsuper, rolbypassrls from pg_roles where rolname = current_user")
    assert len(tables) > 30
    assert {each.owner for each in tables} == {"kosh_migrate"}
    assert (role.rolsuper, role.rolbypassrls) == (False, False)
    for table in tables:
        if table.name == "restaurants.restaurants":
            assert table.walled
        elif table.has_restaurant:
            assert table.walled, table.name
        else:
            assert table.name in WITHOUT_RESTAURANT, f"{table.name} has no restaurant_id"


async def test_sql_without_a_filter_finds_nothing_of_others(database, restaurant, other_restaurant):
    await other_restaurant.add_person("Cashier", "1234", "Secret Person")
    async with database.transaction() as tx:
        tables = [
            row.name
            for row in await tx.all(
                "select table_schema || '.' || table_name as name from information_schema.columns"
                " where column_name = 'restaurant_id' and table_schema = any(:ours)",
                ours=list(OURS),
            )
        ]
        for table in tables:
            others = "where restaurant_id is not null" if table == "core.jobs" else ""
            assert await tx.value(f"select count(*) from {table} {others}") == 0, table
        assert await tx.value("select count(*) from restaurants.restaurants") == 0
        assert await tx.value("select count(*) from identity.users") == 0
    mine = await _restaurant_id(database, restaurant)
    async with database.transaction(mine) as tx:
        for table in tables:
            assert await tx.value(f"select count(*) from {table} where restaurant_id <> :id", id=mine) == 0, table
        assert await tx.value("select count(*) from identity.users") == 1


async def test_nobody_writes_into_another_restaurant(database, restaurant, other_restaurant):
    mine, other = await _restaurant_id(database, restaurant), await _restaurant_id(database, other_restaurant)
    with pytest.raises(ProgrammingError, match="row-level security"):
        async with database.transaction(mine) as tx:
            await tx.run("insert into kitchen.stations values (:id, :other, 'X', 9)", id=uuid.uuid4(), other=other)
    async with database.transaction(mine) as tx:
        assert await tx.run("update restaurants.restaurants set name = 'Mine now' where id = :id", id=other) == 0


async def test_the_api_does_not_find_things_of_others(restaurant, other_restaurant, app):
    cashier = await other_restaurant.add_person("Cashier", "1234", "Other Cashier")
    their_till = await other_restaurant.pair()
    device = (await their_till.get("/device"))["id"]
    dish = str(uuid.uuid4())
    await other_restaurant.office.do(
        "POST", "/setup/dishes", {"id": dish, "name": "Dal", "category": "All", "price": 100, "food": "veg"}
    )
    outlet = (await other_restaurant.office.get("/office/outlets"))["current"]["id"]

    own = await restaurant.add_person("Manager", "9876")
    my_till = await restaurant.pair()
    await my_till.sign_in(own, "9876")
    office = restaurant.office
    tried = {
        "/api/people/{person}/lock": (await my_till.ask("GET", f"/people/{cashier}/lock")).json() is None,
        "/api/people/{person}/rights": not any((await my_till.get(f"/people/{cashier}/rights")).values()),
        "/api/people/{person}/unlock": (
            await my_till.ask("POST", f"/people/{cashier}/unlock", {"manager": own, "pin": "9876"})
        ).is_success,
        "/api/people/{person}": (await office.ask("DELETE", f"/people/{cashier}")).is_success,
        "/api/office/devices/{device}": (await office.ask("DELETE", f"/office/devices/{device}")).status_code == 404,
        "/api/setup/dishes/{dish}": (await office.ask("DELETE", f"/setup/dishes/{dish}")).is_success,
        "/api/setup/steps/{step}": True,
    }
    assert all(tried.values()), tried
    assert (await my_till.ask("POST", "/till/session", {"person": cashier, "pin": "1234"})).status_code == 404
    assert (await office.ask("PUT", "/office/outlets/chosen", {"id": outlet})).status_code == 404
    stolen = {"name": "Mine", "role": "Cashier", "mobile": "", "pin": "1111"}
    assert (await office.ask("PUT", f"/people/{cashier}", stolen)).status_code == 404

    # Nothing happened over there.
    assert (await their_till.sign_in(cashier, "1234"))["session"]["staff"]["name"] == "Other Cashier"
    assert len((await other_restaurant.office.get("/setup"))["dishes"]) == 1
    # A new address with an ID in it must be tried here too.
    with_id = {route.path for route in _routes(app) if "{" in route.path}
    assert with_id == set(tried)


async def test_only_the_right_app_gets_in(restaurant, app, browser):
    """Every address refuses a stranger, except those that are for strangers."""
    for_strangers = {
        "/api/health", "/api/connection", "/api/device", "/api/device/pair", "/api/office/session", "/api/office/codes", "/api/office/codes/current",
        "/api/office/codes/current/again", "/api/office/registrations",
    }  # fmt: skip
    ids = {"person": str(uuid.uuid4()), "device": str(uuid.uuid4()), "dish": str(uuid.uuid4()), "step": "menu"}
    bodies = {
        "/api/till/session": {"person": ids["person"], "pin": "1234"}, "/api/kitchen/session": {"person": ids["person"], "pin": "1234"},
        "/api/people/{person}/unlock": {"manager": ids["person"], "pin": "1234"}, "/api/kitchen/session/workplace": {"workplace": "display"},
        "/api/setup/areas": [], "/api/setup/dishes": {"id": ids["dish"], "name": "x", "category": "x", "price": 1, "food": "veg"},
        "/api/people/{person}": {"name": "x", "role": "Cashier", "mobile": "", "pin": "1234"}, "/api/office/outlets/chosen": {"id": ids["dish"]},
        "/api/pairing-code/app": {"app": "Counter"}, "/api/office/roles": {"names": [], "permissions": []}, "/api/tables/qr-codes": {},
        "/api/setup/details": (await restaurant.office.get("/setup"))["details"] | {"name": "x"},
    }  # fmt: skip
    for route in _routes(app):
        if route.path in for_strangers:
            continue
        for method in route.methods:
            for name in ("counter", "office"):
                path = route.path.removeprefix("/api").format(**ids)
                answer = await browser(name).ask(method, path, bodies.get(route.path))
                assert answer.status_code == 401, (method, route.path, answer.status_code, answer.text)


def _routes(app):
    return [each for each in iter_route_contexts(app.routes) if isinstance(each.route, APIRoute)]


async def _restaurant_id(database, restaurant):
    async with database.transaction() as tx:
        return await tx.value("select restaurant_id from identity.owner_of(:mobile)", mobile=restaurant.mobile)


async def test_who_did_what_never_changes(database, restaurant):
    mine = await _restaurant_id(database, restaurant)
    async with database.transaction(mine) as tx:
        assert await tx.value("select count(*) from core.audit_log where action = 'restaurant.registered'") == 1
    for sql in ("update core.audit_log set action = 'x'", "delete from core.audit_log"):
        with pytest.raises(DBAPIError):
            async with database.transaction(mine) as tx:
                await tx.run(sql)
