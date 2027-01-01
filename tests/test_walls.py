"""Restaurant A cannot reach anything of restaurant B: not through the API, and not even with SQL that forgets to ask."""

import json
import uuid

import pytest
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy.exc import DBAPIError, ProgrammingError

from tests.conftest import Place
from tests.test_sales import BOTH, TODAY

OURS = ("core", "restaurants", "identity", "kitchen", "menu", "floor", "messaging",
        "customers", "orders", "billing", "payments", "cash", "printing", "stock", "staff", "promote", "ai")  # fmt: skip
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
    # A new address with an ID in it must be tried here, or in the next test.
    with_id = {route.path for route in _routes(app) if "{" in route.path}
    assert with_id == set(tried) | set(BILL_PATHS) | set(OFFICE_PATHS) | set(WITHOUT_OWN_ID)


CHOICE = {"code": 1}
WHY = {"reason": "x"}
MONEY = {"mode": "cash", "amount": 100}
# What each address needs, for the methods that send something.
BILL_PATHS = {
    "/api/bills/{bill}": {}, "/api/till/tabs/{bill}": {}, "/api/bills/{bill}/suggestion": {}, "/api/bills/{bill}/hint": {},
    "/api/bills/{bill}/lines": CHOICE, "/api/bills/{bill}/lines/{line}": CHOICE, "/api/bills/{bill}/lines/{line}/quantity": {"quantity": 0},
    "/api/bills/{bill}/lines/{line}/cancel": WHY | {"quantity": 1, "wasted": False}, "/api/bills/{bill}/customer": {"customer": None},
    "/api/bills/{bill}/discount": {"discount": None}, "/api/bills/{bill}/service-charge": {"percent": 0}, "/api/bills/{bill}/place": {"table": None},
    "/api/bills/{bill}/hold": WHY, "/api/bills/{bill}/resume": {}, "/api/bills/{bill}/cancel": WHY, "/api/bills/{bill}/kots": {},
    "/api/bills/{bill}/split": {"groups": []}, "/api/bills/{bill}/merge": {"bill": str(uuid.uuid4())}, "/api/bills/{bill}/bill-request": {},
    "/api/bills/{bill}/parts": {"parts": []}, "/api/bills/{bill}/payments": MONEY, "/api/bills/{bill}/unpaid": WHY,
    "/api/bills/{bill}/take-over": {}, "/api/kots/{kot}/told": {}, "/api/bills/{bill}/ebill": {"mobile": "9822000199"}, "/api/till/customers/{customer}/dues": {},
    "/api/till/customers/{customer}/dues/payments": MONEY, "/api/payment-requests/{request_id}": {}, "/api/prints/{job}/file": {},
    "/api/waitlist/{group}/seat": {"id": str(uuid.uuid4()), "table": "T1"}, "/api/waitlist/{group}/left": {"left": True},
}  # fmt: skip
REFUND = {"lines": None, "amount": 100, "reason": "x"}
A_DISH = {
    "code": 900, "letters": "", "name": "Mine now", "hindi": "", "description": "", "descriptionHindi": "", "category": "Food", "station": "Tandoor", "gst": "5%",
    "hsn": "", "food": "veg", "price": 100, "otherPrices": {}, "notAt": [], "sizes": [], "addOns": [], "soldOn": [], "hours": None, "photo": None, "popular": False,
}  # fmt: skip
A_PART = {"itemId": None, "quantity": 0, "cost": 100}
A_SUPPLIER = {"name": "Mine now", "sells": "", "mobile": "9822000101", "days": 7}
AN_ORDER = {
    "supplierId": str(uuid.uuid4()),
    "deliverBy": "2027-01-05",
    "lines": [{"itemId": str(uuid.uuid4()), "quantity": 1}],
    "send": True,
}
A_POST = {
    "offer": "Mine now", "language": "english", "caption": "x", "captionHindi": "", "channels": [], "group": None,
    "poster": {"headline": "x", "lines": "", "headlineHindi": "", "linesHindi": "", "design": 0, "dishes": [1, 2], "photo": None},
}  # fmt: skip
A_CUSTOMER = {"name": "Mine now", "birthday": None, "note": ""}
# The same for the Back office.
A_QUESTION = {"id": "00000000-0000-4000-8000-000000000001", "question": "Sales today?"}
A_PLAN = {"message": None, "when": "x", "outlet": "x", "until": "2030-01-01", "extra": False}
OFFICE_PATHS = {
    "/api/office/sales/{sale}": {}, "/api/office/sales/{sale}/refund": REFUND, "/api/office/sales/{sale}/void": {"reason": "x", "pin": "1234"},
    "/api/office/sales/{sale}/send": {"mobile": "9822000199"}, "/api/office/sales/{sale}/print": {}, "/api/office/prints/{job}/file": {},
    "/api/office/reports/gst/bills/{sale}/gstin": {"gstin": "27ABCDE1234F1Z0"}, "/api/office/checks/{check}/answer": {"answer": "keep"},
    "/api/office/printers/{printer}": {}, "/api/office/printers/{printer}/test": {}, "/api/people/{person}/pin": {"pin": "1111"},
    "/api/people/{person}/office-access": {"allowed": True}, "/api/office/dishes/{dish}": A_DISH, "/api/office/dishes/{dish}/stock": {"inStock": False},
    "/api/office/add-ons/{add_on}": {"name": "Mine now", "hindi": "", "price": 1, "dishes": []}, "/api/office/customers/{customer}": A_CUSTOMER,
    "/api/office/customers/{customer}/note": {"note": "x"}, "/api/office/customers/{customer}/consent": {"agreed": True},
    "/api/office/customers/{customer}/messages": {"text": "Hello"}, "/api/office/customers/{customer}/dues/payments": {"way": "upi", "amount": 100}, "/api/office/customer-groups/{group}": {},
    "/api/office/feedback/{bill}/hidden": {"why": "insults"}, "/api/office/invitations/{invitation}": {"message": "x"}, "/api/office/invitations/{invitation}/sent": {},
    "/api/office/stock/{item}": {}, "/api/office/stock/{item}/adjust": {"thereIs": 1, "reason": "x"}, "/api/office/stock-count/lines/{item}": {"counted": 1, "reason": ""},
    "/api/office/recipes/{dish}": {"ingredients": [A_PART]}, "/api/office/suggested-recipes/{dish}": {}, "/api/office/suppliers/{supplier}": A_SUPPLIER,
    "/api/office/suppliers/{supplier}/payments": {"amount": 1, "how": "upi", "reference": ""}, "/api/office/purchase-orders/{order}": AN_ORDER,
    "/api/office/purchase-orders/{order}/cancel": {}, "/api/office/purchase-orders/{order}/photo": {},
    "/api/office/purchase-orders/{order}/receive": {"lines": [], "billNumber": "", "payment": "later", "note": "", "photo": None},
    "/api/office/pay/{month}/payslips/{person}/send": {}, "/api/office/posts/{post}": A_POST,
    "/api/office/conversations/{conversation}/questions": A_QUESTION, "/api/office/questions/{turn}": {}, "/api/office/actions/{turn}": {"numbers": [1]},
    "/api/office/actions/{turn}/approve": {}, "/api/office/actions/{turn}/cancel": {}, "/api/office/actions/{turn}/undo": {},
    "/api/office/ideas/{idea}": {}, "/api/office/ideas/{idea}/approve": A_PLAN, "/api/office/ideas/{idea}/dismiss": {"because": "x"},
    "/api/office/ideas/{idea}/bring-back": {}, "/api/office/ideas/lessons/{lesson}": {}, "/api/office/offers/{offer}/refuse": {}, "/api/office/posts/words/{wording}": {},
    "/api/office/pictures/{picture}": {}, "/api/office/pictures/{picture}/use": {}, "/api/office/posts/pictures/{picture}": {}, "/api/office/dishes/{dish}/photo": {"photo": None},
    "/api/office/approvals/{request_id}/answer": {"agreed": True}, "/api/office/posts/{post}/publish": {"channels": ["whatsapp"], "at": None}, "/api/office/posts/{post}/unschedule": {},
}  # fmt: skip
WITHOUT_OWN_ID = {
    "/api/files/{file}": "a photo on the menu, for every guest",
    "/api/office/reports/z/{day}": "a date, looked up in the own outlet",
    "/api/office/rosters/{monday}": "a week of the own outlet",
    "/api/office/rosters/{monday}/copy": "the same",
    "/api/office/rosters/{monday}/publish": "the same",
    "/api/office/pay/{month}": "a month of the own outlet",
    "/api/office/pay/{month}/approve": "the same",
    # test_staff.py tries this one, and the other addresses for staff, with people of another restaurant.
    "/api/office/pay/{month}/paid": "the same",
    "/api/office/pay/{month}/days": "the same",
    "/api/office/banks/{ifsc}": "a branch of a bank, the same for everyone",
    "/api/office/pay/{month}/exports": "the same",
    "/api/office/pay/{month}/overtime": "the same",
    # test_posting.py tries this one with an owner of another restaurant.
    "/api/office/post-talks/{chat}": "a talk of this person, made by the app",
    "/api/tables/{table}/seat": "a name such as T1, looked up in the own outlet",
    "/api/tables/{table}/move": "the same",
    "/api/kots/{number}": "a number, looked up in the own outlet",
    "/api/kitchen/tickets/{number}/reopen": "the same",
    # test_devices_and_pins.py tries these with a manager of another restaurant.
    "/api/approvals/requests/{request_id}": "for the device that asked",
    "/api/approvals/requests/{request_id}/answer": "for the managers of this outlet",
    "/api/kitchen/tickets/{number}/seen": "the same",
    "/api/dishes/{code}/stock": "a code, looked up in the own menu",
    "/api/pay/{key}": "a long secret, for the guest",
    "/api/pay/{key}/{result}": "the same",
    # test_guests.py tries these with a guest and a till of another restaurant, and with another guest's phone.
    "/api/orders/{number}/pickup-times": "a number, looked up in the own outlet",
    "/api/orders/{number}/accept": "the same",
    "/api/orders/{number}/reject": "the same",
    "/api/waiter-calls/{call}/done": "looked up in the own outlet",
    "/api/guest/orders/{number}/seen": "looked up among the orders of this phone",
    "/api/guest/pickup/orders/{number}": "the same",
    "/api/guest/pickup/orders/{number}/rating": "the same",
    "/api/guest/pickup/drafts/{number}/payment-requests": "the same",
    "/api/guest/pickup/payment-requests/{request_id}": "the same",
    "/api/guest/pickup/payment-requests/{request_id}/checkout": "the same",
    "/api/guest/visit/bills/{bill}/payment-requests": "looked up among the bills of this table",
    "/api/guest/visit/payment-requests/{request_id}": "the same",
    "/api/guest/visit/payment-requests/{request_id}/checkout": "the same",
}


async def test_bills_of_others_are_not_found(place, other_restaurant, app, admin):
    theirs = await Place(other_restaurant, admin).open()
    bill = await theirs.start("Dal")
    person = await theirs.till.do("POST", "/till/customers", {"mobile": "9822000199", "name": "Rohan"})
    asked = await theirs.till.do("POST", "/payment-requests", {"bill": bill["id"], "mode": "upi", "amount": 100})
    ids = {"bill": bill["id"], "line": bill["lines"][0]["id"], "customer": person["id"], "request_id": asked["id"]}
    other = await theirs.start("Naan")
    await theirs.till.do("POST", f"/bills/{other['id']}/kots", {})
    ids["kot"] = (await theirs.kitchen.get("/kitchen/tickets"))[0]["id"]
    ids["job"] = (await theirs.paper(bill))["id"]
    ids["group"] = str(uuid.uuid4())
    await theirs.till.do("POST", "/waitlist", {"id": ids["group"], "name": "Rohan", "guests": 2})
    before = await theirs.till.get(f"/bills/{bill['id']}")
    for route in _routes(app):
        if route.path not in BILL_PATHS:
            continue
        for method in route.methods:
            path = route.path.removeprefix("/api").format(**ids)
            body = None if method in ("GET", "DELETE") else BILL_PATHS[route.path]
            answer = await place.till.ask(method, path, body)
            nothing = answer.is_success and answer.json() in (None, [])
            assert answer.status_code == 404 or nothing, (method, route.path, answer.status_code, answer.text)
    mine = await place.start("Dal")
    for path, body in (
        (f"/bills/{mine['id']}/merge", {"bill": bill["id"]}),
        ("/payment-requests", {"bill": bill["id"], "mode": "upi", "amount": 100}),
        ("/prints", {"kind": "bill", "bill": bill["id"]}),
    ):
        assert (await place.till.ask("POST", path, body)).status_code == 404, path
    customer = {"customer": person["id"]}
    assert (await place.till.ask("PUT", f"/bills/{mine['id']}/customer", customer)).status_code == 404
    assert await place.till.do("POST", "/till/customers/find", {"mobile": "9822000199"}) is None
    assert await theirs.till.get(f"/bills/{bill['id']}") == before
    assert (await place.till.get("/waitlist"))["groups"] == []
    assert [each["name"] for each in (await theirs.till.get("/waitlist"))["groups"]] == ["Rohan"]


async def test_the_back_office_does_not_find_things_of_others(place, other_restaurant, app, admin, database):
    theirs = await Place(other_restaurant, admin).open()
    office = other_restaurant.office
    bill = await theirs.start("Dal")
    customer = await theirs.till.do("POST", "/till/customers", {"mobile": "9822000199", "name": "Rohan"})
    await theirs.pay(bill, 21000)
    ids = {
        "sale": bill["id"],
        "bill": bill["id"],
        "customer": customer["id"],
        "person": theirs.manager,
        "month": "2026-01",
        "job": (await theirs.paper(bill))["id"],
    }
    ids["dish"] = (await office.get("/setup"))["dishes"][0]["id"]
    ids["printer"], ids["add_on"], ids["group"], ids["check"] = (str(uuid.uuid4()) for _ in range(4))
    await office.do(
        "POST",
        "/office/printers",
        {"id": ids["printer"], "name": "Hot", "connection": "", "prints": "kots", "station": None},
    )
    await office.do(
        "PUT", f"/office/add-ons/{ids['add_on']}", {"name": "Butter", "hindi": "", "price": 1, "dishes": [ids["dish"]]}
    )
    group = {"id": ids["group"], "name": "Often", "rule": {"kind": "visits", "value": 1}}
    await office.do("POST", "/office/customer-groups", group)
    async with database.transaction(await _restaurant_id(database, other_restaurant)) as tx:
        await tx.run(
            "insert into core.checks (id, restaurant_id, outlet_id, kind, subject_id, amount)"
            " select :id, restaurant_id, id, 'extra-payment', :bill, 100 from restaurants.outlets",
            id=ids["check"], bill=bill["id"],
        )  # fmt: skip
        await tx.run(
            "insert into customers.feedback (order_id, restaurant_id, outlet_id, stars, words, business_day, is_public)"
            " select :bill, restaurant_id, id, 1, 'Cold', current_date, true from restaurants.outlets",
            bill=bill["id"],
        )  # fmt: skip

    ids["invitation"] = str(uuid.uuid4())
    async with database.transaction(await _restaurant_id(database, other_restaurant)) as tx:
        await tx.run(
            "insert into stock.suggested_recipes (dish_id, restaurant_id, parts) select id, restaurant_id, '[]' from menu.dishes where id = :dish",
            dish=ids["dish"],
        )
        await tx.run(
            "insert into customers.invitations (id, restaurant_id, customer_id, reason, message, valid_until)"
            " select :id, restaurant_id, id, 'x', 'Hello {name}', current_date from customers.customers limit 1",
            id=ids["invitation"],
        )

    ids["supplier"], ids["item"], ids["order"] = (str(uuid.uuid4()) for _ in range(3))
    await office.do("PUT", f"/office/suppliers/{ids['supplier']}", A_SUPPLIER | {"name": "Mandi"})
    item = {"id": ids["item"], "name": "Rice", "unit": "kg", "kind": "Other", "place": "Bar", "quantity": 1000, "price": 100, "supplierId": ids["supplier"]}  # fmt: skip
    await office.do("POST", "/office/stock", {"items": [item]})
    rice = {"itemId": ids["item"], "quantity": 100}
    await office.do("PUT", f"/office/recipes/{ids['dish']}", {"ingredients": [rice | {"cost": 0}]})
    await office.do("PUT", f"/office/purchase-orders/{ids['order']}", AN_ORDER | {"supplierId": ids["supplier"], "lines": [rice]})  # fmt: skip

    ids["post"] = str(uuid.uuid4())
    await office.do("PUT", f"/office/posts/{ids['post']}", A_POST)
    await office.do("POST", "/office/pictures", {"dishes": [ids["dish"]]})
    ids["picture"] = (await office.get("/office/pictures"))["photos"][0]["id"]
    ids["conversation"], ids["turn"], ids["wording"], ids["idea"], ids["offer"] = (str(uuid.uuid4()) for _ in range(5))
    question = {"id": ids["turn"], "question": "Change Dal to 220"}
    await office.do("POST", f"/office/conversations/{ids['conversation']}/questions", question)
    await office.do("POST", "/office/posts/words", {"id": ids["wording"], "offer": "Dal at ₹179"})
    async with database.transaction(await _restaurant_id(database, other_restaurant)) as tx:
        facts = json.dumps({"people": 10, "agreed": 10, "average": 1, "back": 1, "favourites": [], "restaurant": "x"})
        await tx.run(
            "insert into ai.ideas (id, restaurant_id, outlet_id, kind, subject, facts, title, reason, why, worth)"
            " select :id, restaurant_id, id, 'invite-back', 'away', cast(:facts as jsonb), 'x', 'x', 'x', 1 from restaurants.outlets",
            id=ids["idea"], facts=facts,
        )  # fmt: skip
        ids["lesson"] = str(uuid.uuid4())
        await tx.run(
            "insert into ai.lessons (id, restaurant_id, outlet_id, kind, lesson) select :id, restaurant_id, id, 'owner', 'x' from restaurants.outlets",
            id=ids["lesson"],
        )
        await tx.run(
            "insert into promote.offers (id, restaurant_id, outlet_id, kind, subject, offer, title, reason, expected)"
            " select :id, restaurant_id, id, 'dish', 'x', 'x', 'x', 'x', '' from restaurants.outlets",
            id=ids["offer"],
        )

    asked = {"id": str(uuid.uuid4()), "action": "discount", "subject": bill["id"], "amount": 100, "reason": "x"}
    await theirs.till.do("POST", "/approvals/requests", asked)
    ids["request_id"] = asked["id"]

    async def everything():
        paths = (
            "approvals",
            "menu",
            "customers",
            "customer-groups",
            "feedback?most=9",
            "printers",
            "people",
            "stock",
            "recipes",
            "suppliers",
            "purchase-orders",
            "promote",
            "conversations",
            "ideas?status=waiting",
            "ideas/lessons",
            f"sales/{bill['id']}",
            "dashboard?" + BOTH,
        )
        return [await office.get(f"/office/{path}") for path in paths]

    before = await everything()
    for route in _routes(app):
        if route.path not in OFFICE_PATHS:
            continue
        for method in route.methods:
            path = route.path.removeprefix("/api").format(**ids)
            body = None if method in ("GET", "DELETE") else OFFICE_PATHS[route.path]
            answer = await place.restaurant.office.ask(method, path, body)
            # Removing something that is not there is fine: nothing happens.
            nothing = answer.is_success and (method in ("DELETE", "PUT") or answer.json() in (None, []))
            assert answer.status_code in (404, 409) or nothing, (method, route.path, answer.status_code, answer.text)
    assert await everything() == before
    mine = await place.restaurant.office.get("/office/customers")
    assert mine["people"] == []


async def test_only_the_right_app_gets_in(restaurant, app, browser):
    """Every address refuses a stranger, except those that are for strangers."""
    for_strangers = {
        "/api/health", "/api/connection", "/api/device", "/api/device/pair", "/api/office/session", "/api/office/codes", "/api/office/codes/current",
        "/api/office/codes/current/again", "/api/office/registrations", "/api/webhooks/razorpay", "/api/pay/{key}", "/api/pay/{key}/{result}",
        "/api/guest/scan", "/api/files/{file}",
    }  # fmt: skip
    ids = {
        "person": str(uuid.uuid4()),
        "device": str(uuid.uuid4()),
        "dish": str(uuid.uuid4()),
        "step": "menu",
        "ifsc": "HDFC0000123",
        "table": "T1",
        "number": 1,
        "code": 1,
    }
    names = (
        "bill",
        "line",
        "kot",
        "customer",
        "request_id",
        "job",
        "call",
        "sale",
        "check",
        "printer",
        "add_on",
        "group",
        "file",
        "item",
        "supplier",
        "order",
        "post",
        "conversation",
        "turn",
        "idea",
        "invitation",
        "lesson",
        "offer",
        "wording",
        "picture",
        "chat",
    )
    ids |= {name: str(uuid.uuid4()) for name in names} | {
        "day": "2026-01-01",
        "monday": "2026-01-05",
        "month": "2026-01",
    }
    wish = {"dishes": [CHOICE], "name": "x", "mobile": "9822000199", "askedFor": 1}
    bodies = {
        "/api/sync": {"now": 1, "oldest": 1, "commands": []}, "/api/till/heartbeat": {"now": 1, "waiting": 0, "waitingBills": 0},
        "/api/till/session": {"person": ids["person"], "pin": "1234"}, "/api/kitchen/session": {"person": ids["person"], "pin": "1234"},
        "/api/people/{person}/unlock": {"manager": ids["person"], "pin": "1234"}, "/api/kitchen/session/workplace": {"workplace": "display"},
        "/api/setup/areas": [], "/api/setup/dishes": {"id": ids["dish"], "name": "x", "category": "x", "price": 1, "food": "veg"},
        "/api/people/{person}": {"name": "x", "role": "Cashier", "mobile": "", "pin": "1234"}, "/api/office/outlets/chosen": {"id": ids["dish"]},
        "/api/pairing-code/app": {"app": "Counter"}, "/api/office/roles": {"names": [], "permissions": []}, "/api/tables/qr-codes": {},
        "/api/setup/details": (await restaurant.office.get("/setup"))["details"] | {"name": "x"}, "/api/prints": {"kind": "z-report", "number": 1},
        "/api/tables/{table}/seat": {"id": ids["bill"], "guests": 1}, "/api/tables/{table}/move": {"table": "T2"},
        "/api/waitlist": {"id": ids["group"], "name": "x", "guests": 2},
        "/api/dishes/{code}/stock": {"inStock": True}, "/api/bills": {"id": ids["bill"], "kind": "takeaway", "first": None},
        "/api/till/customers/find": {"mobile": "9822000199"}, "/api/till/customers": {"mobile": "9822000199", "name": "x"},
        "/api/approvals": {"person": ids["person"], "pin": "1234", "action": "discount"},
        "/api/people/own-pin": {"old": "1234", "new": "4321"}, "/api/approvals/requests/{request_id}/answer": {"agreed": True},
        "/api/approvals/requests": {"id": ids["bill"], "action": "discount", "reason": "x"}, "/api/office/approvals/{request_id}/answer": {"agreed": True}, "/api/captain/buzz": {"buzz": True},
        "/api/day/cash-count": {"value": 100, "pieces": 1}, "/api/day/cash-reason": WHY, "/api/day/cash-out": {"amount": 1, "whatFor": "x"},
        "/api/payment-requests": {"bill": ids["bill"], "mode": "upi", "amount": 1}, "/api/kitchen/tickets/{number}/reopen": {},
        "/api/kitchen/tickets/{number}/seen": {"lines": []},
        **{f"/api/kitchen/lines/{what}": {"lines": []} for what in ("ready", "not-ready", "served", "not-served")}, **BILL_PATHS,
        "/api/orders/paused": {"paused": True}, "/api/orders/{number}/accept": {"readyAt": None}, "/api/orders/{number}/reject": WHY,
        "/api/guest/visit/rating": {"stars": 5}, "/api/guest/pickup/orders/{number}/rating": {"stars": 5},
            "/api/guest/visit/orders": {"dishes": [CHOICE]}, "/api/guest/visit/bill-request": {"payBy": "upi"}, "/api/guest/pickup/drafts": wish,
        "/api/guest/pickup/orders": wish, "/api/guest/pickup/payment-requests/{request_id}/checkout": {"payment": "x", "signature": "x"},
        "/api/guest/visit/payment-requests/{request_id}/checkout": {"payment": "x", "signature": "x"},
    }  # fmt: skip
    office = restaurant.office
    item = {"id": ids["item"], "name": "Rice", "unit": "kg", "kind": "Other", "place": "Bar", "quantity": 1, "price": 1, "supplierId": None}  # fmt: skip
    bodies |= OFFICE_PATHS | {
        "/api/guest/visit/waiter-call": {"need": "water"}, 
        "/api/office/settings/outlet": (await office.get("/office/settings/outlet"))["settings"], "/api/office/outlets": {"id": ids["bill"], "name": "x"},
        "/api/office/settings/bill": (await office.get("/office/settings/bill"))["settings"], "/api/office/pin": {"pin": "1234"},
        "/api/office/settings/payments": (await office.get("/office/settings/payments"))["settings"], "/api/office/plan": {"name": "Starter"},
        "/api/office/printers": {"id": ids["bill"], "name": "x", "connection": "", "prints": "bills", "station": None},
        "/api/office/prices": {"prices": [], "notAt": {}}, "/api/office/categories": {"before": None, "category": {"name": "x", "hindi": "", "gst": "5%", "shown": True}},
        "/api/office/categories/place": {"name": "x", "to": 0}, "/api/office/categories/removal": {"name": "x"},
        "/api/office/customers": A_CUSTOMER | {"id": ids["bill"], "mobile": "9822000199", "agreed": False},
        "/api/office/feedback/{bill}/hidden": {"why": None}, "/api/office/ideas/lessons": {"text": "x"},
        "/api/office/customer-groups": {"id": ids["bill"], "name": "x", "rule": {"kind": "visits", "value": 1}},
        "/api/office/loyalty": (await office.get("/office/loyalty"))["settings"], "/api/office/contacts/columns": {"index": 0, "goesTo": "Name"},
        "/api/office/contacts/people": {"agreed": False}, "/api/office/menu/import/save": {"dishes": [], "goesOn": False},
        "/api/office/pictures": {"dishes": [ids["dish"]]}, "/api/office/posts/pictures": {"id": ids["post"], "shows": "Dal"},
        "/api/office/posts/words": {"id": ids["post"], "offer": "x"}, "/api/office/post-talks/{chat}": {"id": ids["post"], "said": "x"}, "/api/office/offers/restore": {"id": None},
        "/api/office/suggested-recipes/accept": {"recipes": [{"dishId": ids["dish"], "ingredients": [{"name": "Rice", "quantity": 1}]}]},
        "/api/office/stock-prices": {"items": [{"itemId": ids["item"], "price": 1, "quantity": 1}]},
        "/api/office/stock": {"items": [item]}, "/api/office/wastage": {"itemId": ids["item"], "quantity": 1, "reason": "x"}, "/api/office/purchase-orders/cover": [],
        "/api/office/attendance": {"day": str(TODAY), "marks": {ids["person"]: "present"}}, "/api/office/shifts": {"person": ids["person"], "day": str(TODAY), "shift": "day"},
        "/api/office/pay/{month}/paid": {"people": [ids["person"]], "paid": True}, "/api/office/pay/{month}/exports": {"format": "excel"},
        "/api/office/pay/{month}/overtime": {"person": ids["person"], "minutes": 60},
        "/api/office/pay/{month}/days": {"days": [{"person": ids["person"], "day": str(TODAY), "mark": "present"}]},
        "/api/office/razorpay": {"keyId": "rzp_test_Abcdefgh", "secret": "0123456789"}, "/api/setup/payments": {"upiId": "", "googleLink": ""}, "/api/office/instagram": {"code": "x", "state": "x"},
        "/api/office/advances": {"person": ids["person"], "amount": 100},
        "/api/office/sales-export/send": {"from": str(TODAY), "to": str(TODAY)}, "/api/office/exports": {"what": "bills", "from": "2026-01-01", "to": "2026-01-01", "format": "excel", "sheets": []},
    }  # fmt: skip
    questions = {
        "/api/till/approvers": "?action=discount",
        "/api/day/cash-hint": "?difference=-100",
        "/api/bills": "?state=open",
        "/api/office/customer-groups/count": "?kind=visits&value=1",
        "/api/office/contacts": "?file=x",
        "/api/office/attendance": "?month=2026-01",
        "/api/office/ideas": "?status=waiting",
        "/api/office/menu/import/files": "?name=x.jpg",
        "/api/office/menu/import/page": "?name=x.jpg",
    }
    for route in _routes(app):
        if route.path in for_strangers:
            continue
        for method in route.methods:
            for name in ("counter", "office"):
                path = route.path.removeprefix("/api").format(**ids) + questions.get(
                    route.path, f"?{BOTH}" if "/office/" in route.path else ""
                )
                if method != "GET" and route.path in FILES:
                    headers = {"Idempotency-Key": ids["bill"], "Content-Type": "application/octet-stream"}
                    answer = await browser(name).http.request(method, path, content=b"x", headers=headers)
                else:
                    answer = await browser(name).ask(method, path, bodies.get(route.path))
                assert answer.status_code == 401, (method, route.path, answer.status_code, answer.text)


FILES = (
    "/api/office/files",
    "/api/office/contacts",
    "/api/office/stock/sheet",
    "/api/office/purchase-orders/photos",
    "/api/office/posts/photos",
    "/api/office/menu/import/files",
    "/api/office/menu/import/page",
)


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
