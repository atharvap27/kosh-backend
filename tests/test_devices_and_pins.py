import asyncio
import uuid


async def test_pairing_a_till(restaurant, browser):
    till = browser("counter")
    assert await till.get("/device") is None
    till = await restaurant.pair()
    assert (await till.get("/device"))["name"] == "Till 1"
    assert (await till.get("/till"))["restaurant"] == "Test Kitchen"
    second = await restaurant.pair()
    assert (await second.get("/device"))["name"] == "Till 2"
    listed = await restaurant.office.get("/office/devices")
    assert [(each["name"], each["app"], each["online"]) for each in listed] == [
        ("Till 1", "Counter", True),
        ("Till 2", "Counter", True),
    ]


async def test_a_code_is_for_one_app_once_and_ten_minutes(restaurant, browser, admin):
    code = (await restaurant.office.do("POST", "/pairing-code"))["code"]
    kitchen, till = browser("kitchen"), browser("counter")
    body = {"code": code.lower(), "type": "Android"}
    assert await kitchen.do("POST", "/device/pair", body) == {"status": "other-app", "app": "Counter"}
    assert await till.do("POST", "/device/pair", {"code": "XXXXXX", "type": "x"}) == {"status": "wrong"}
    both = await asyncio.gather(*(browser("counter").do("POST", "/device/pair", body) for _ in range(2)))
    assert sorted(each["status"] for each in both) == ["ok", "wrong"]

    code = (await restaurant.office.do("POST", "/pairing-code"))["code"]
    await admin(f"update identity.pairing_codes set expires_at = now() where code = '{code}'")
    assert await till.do("POST", "/device/pair", {"code": code, "type": "x"}) == {"status": "expired"}


async def test_pairing_tries_are_limited(browser):
    till = browser("counter")
    answers = [await till.ask("POST", "/device/pair", {"code": "XXXXXX", "type": "x"}) for _ in range(11)]
    assert [each.status_code for each in answers] == [200] * 10 + [429]


async def test_right_pairing_codes_are_not_counted(restaurant, browser):
    """A large restaurant sets up all its devices in one evening."""
    for _ in range(11):
        await restaurant.pair()
    tries = [await browser("counter").ask("POST", "/device/pair", {"code": "XXXXXX", "type": "x"}) for _ in range(11)]
    assert [each.status_code for each in tries] == [200] * 10 + [429]


async def test_a_removed_device_is_out_at_once_and_can_come_back(restaurant):
    cashier = await restaurant.add_person("Cashier", "1234")
    till = await restaurant.pair()
    await till.sign_in(cashier, "1234")
    assert (await till.ask("GET", "/menu")).status_code == 200
    device = (await till.get("/device"))["id"]
    await restaurant.office.do("DELETE", f"/office/devices/{device}")
    assert await till.get("/device") is None
    assert (await till.ask("GET", "/menu")).status_code == 401
    assert (await till.ask("GET", "/till/people")).status_code == 401
    again = await restaurant.pair()
    assert (await again.sign_in(cashier, "1234"))["status"] == "ok"


async def test_signing_in_with_a_pin(restaurant):
    cashier = await restaurant.add_person("Cashier", "1234", "Sunita Pawar")
    chef = await restaurant.add_person("Head chef", "5678")
    till = await restaurant.pair()
    assert [each["name"] for each in await till.get("/till/people")] == ["Sunita Pawar"], "chefs may not bill"
    assert (await till.get("/till/session"))["status"] == "signed-out"
    assert (await till.ask("GET", "/menu")).status_code == 401
    assert (await till.ask("POST", "/till/session", {"person": chef, "pin": "5678"})).status_code == 404
    result = await till.sign_in(cashier, "1234")
    assert result["session"] == {"staff": {"id": cashier, "name": "Sunita Pawar", "role": "Cashier"}, "openBills": 0}
    assert (await till.get("/till/session"))["status"] == "signed-in"
    await till.do("POST", "/till/session/lock")
    state = await till.get("/till/session")
    assert (state["status"], state["session"]["staff"]["name"]) == ("locked", "Sunita Pawar")
    assert (await till.ask("GET", "/menu")).status_code == 401


async def test_five_wrong_pins_lock_the_name_on_every_device(restaurant, admin):
    cashier = await restaurant.add_person("Cashier", "1234")
    manager = await restaurant.add_person("Manager", "9876")
    one, two = await restaurant.pair(), await restaurant.pair()
    # Five tries at the same moment, on two devices, count as five.
    tries = await asyncio.gather(*(each.sign_in(cashier, "0000") for each in (one, two, one, two, one)))
    assert sorted(each.get("triesLeft", 0) for each in tries) == [0, 1, 2, 3, 4]
    assert (await two.sign_in(cashier, "1234"))["status"] == "locked"
    assert await two.get(f"/people/{cashier}/lock") > 0

    path = f"/people/{cashier}/unlock"
    assert (await one.ask("POST", path, {"manager": cashier, "pin": "1234"})).status_code == 403
    assert await one.do("POST", path, {"manager": manager, "pin": "1111"}) == {"status": "wrong", "triesLeft": 4}
    assert await one.do("POST", path, {"manager": manager, "pin": "9876"}) == {"status": "ok"}
    assert (await two.sign_in(cashier, "1234"))["status"] == "ok"

    for _ in range(5):
        await one.sign_in(cashier, "0000")
    await admin(f"update identity.pin_tries set locked_until = now() where person_id = '{cashier}'")
    assert await one.sign_in(cashier, "0000") == {"status": "wrong", "triesLeft": 4}, (
        "a finished lock starts the count again"
    )


async def test_the_kitchen_keeps_its_workplace(restaurant):
    chef = await restaurant.add_person("Tandoor chef", "6789")
    await restaurant.add_person("Cashier", "1234")
    screen = await restaurant.pair("Kitchen")
    assert [each["role"] for each in await screen.get("/kitchen/people")] == ["Tandoor chef"]
    assert await screen.get("/kitchen/session") is None
    await screen.sign_in(chef, "6789", "kitchen")
    assert (await screen.get("/kitchen/session"))["workplace"] is None
    await screen.do("PUT", "/kitchen/session/workplace", {"workplace": "display"})
    assert (await screen.get("/kitchen/session"))["workplace"] == "display"
    await screen.do("DELETE", "/kitchen/session")
    assert await screen.get("/kitchen/session") is None


async def test_an_own_role_works_on_the_captains_phone(restaurant):
    """A waiter who may take orders signs in there. A role that may do nothing there is not in the list."""
    roles = await restaurant.office.get("/office/roles")
    take_orders = [[name == "Take orders and bill", False] for name in (each["name"] for each in roles["permissions"])]
    await restaurant.office.do(
        "PUT",
        "/office/roles",
        {
            "names": [*roles["names"], "Waiter", "Guard"],
            "permissions": [
                {**each, "allowed": [*each["allowed"], *extra]}
                for each, extra in zip(roles["permissions"], take_orders, strict=True)
            ],
        },
    )
    waiter = await restaurant.add_person("Waiter", "1111")
    guard = await restaurant.add_person("Guard", "2222")
    phone = await restaurant.pair("Captain")
    assert [each["role"] for each in await phone.get("/kitchen/people")] == ["Waiter"]
    assert (await phone.sign_in(waiter, "1111", "kitchen"))["status"] == "ok"
    refused = await phone.ask("POST", "/kitchen/session", {"person": guard, "pin": "2222"})
    assert refused.status_code == 404


async def test_removing_a_person_or_changing_a_pin_counts_at_once(restaurant):
    cashier = await restaurant.add_person("Cashier", "1234")
    till = await restaurant.pair()
    await till.sign_in(cashier, "1234")
    await restaurant.office.do(
        "PUT", f"/people/{cashier}", {"name": "C", "role": "Cashier", "mobile": "", "pin": "4321"}
    )
    assert (await till.sign_in(cashier, "1234"))["status"] == "wrong"
    assert (await till.sign_in(cashier, "4321"))["status"] == "ok"
    await restaurant.office.do("DELETE", f"/people/{cashier}")
    assert (await till.ask("GET", "/menu")).status_code == 401
    assert (await till.get("/till/session"))["status"] == "signed-out"
    assert await till.get("/till/people") == []


async def test_rights_follow_the_roles_table(restaurant):
    captain = await restaurant.add_person("Captain", "3456")
    till = await restaurant.pair()
    await till.sign_in(captain, "3456")
    rights = await till.get(f"/people/{captain}/rights")
    assert rights == {
        "bill": True,
        "small-discount": False,
        "large-discount": False,
        "void": False,
        "close-day": False,
        "mark-ready": False,
        "mark-out": False,
    }
    roles = await restaurant.office.get("/office/roles")
    assert roles["names"] == ["Manager", "Cashier", "Captain", "Chef"]
    for line in roles["permissions"]:
        line["allowed"][2] = line["name"] in ("Take orders and bill", "Give larger discounts", "Close the day")
    await restaurant.office.do("PUT", "/office/roles", roles)
    rights = await till.get(f"/people/{captain}/rights")
    assert (rights["small-discount"], rights["large-discount"], rights["close-day"]) == (True, True, True)
    # A role that someone has cannot go away.
    without = {
        "names": ["Manager"],
        "permissions": [{"name": each["name"], "allowed": each["allowed"][:1]} for each in roles["permissions"]],
    }
    answer = await restaurant.office.ask("PUT", "/office/roles", without)
    assert answer.json()["detail"] == "Someone still works as Captain. Give them another role first."


async def test_a_pin_is_never_stored_or_sent_back(restaurant, database):
    await restaurant.add_person("Cashier", "7351")
    setup = await restaurant.office.ask("GET", "/setup")
    assert "7351" not in setup.text
    assert "pin" not in setup.json()["staff"][0]
    async with database.transaction() as tx:
        await tx.enter_restaurant(
            await tx.value("select restaurant_id from identity.owner_of(:mobile)", mobile=restaurant.mobile)
        )
        assert (await tx.value("select pin_hash from identity.people where title = 'Cashier'")).startswith("$argon2id$")


async def test_changing_your_own_pin(place):
    till = place.till
    assert await till.do("POST", "/people/own-pin", {"old": "1111", "new": "2222"}) == {
        "status": "wrong",
        "triesLeft": 4,
    }
    assert (await till.ask("POST", "/people/own-pin", {"old": "1234", "new": "1234"})).status_code == 409
    assert await till.do("POST", "/people/own-pin", {"old": "1234", "new": "2222"}) == {"status": "ok"}
    assert (await till.get("/till/session"))["status"] == "signed-in", "they go on working"
    assert (await till.sign_in(place.cashier, "1234"))["status"] == "wrong"
    assert (await till.sign_in(place.cashier, "2222"))["status"] == "ok"
    lines = (await place.restaurant.office.get("/office/activity"))["lines"]
    assert "own PIN" in lines[0]["what"], lines[0]
    mine = await place.restaurant.office.get(f"/office/activity?person={place.cashier}")
    assert {line["who"] for line in mine["lines"]} == {"Sunita Pawar"}
    assert str(place.cashier) in {each["id"] for each in mine["people"]}


def _question(bill, amount=5000, action="discount"):
    return {
        "id": str(uuid.uuid4()),
        "action": action,
        "subject": bill["id"],
        "amount": amount,
        "reason": "25% off, ₹50",
    }


async def test_a_manager_agrees_on_their_own_phone(place, other_restaurant):
    till, office = place.till, place.restaurant.office
    bill = await place.start("Dal")
    discount = {"discount": {"kind": "percent", "value": 25, "reason": "Guest waited too long"}}
    path = f"/bills/{bill['id']}/discount"
    assert (await till.ask("PUT", path, discount)).status_code == 409

    asked = _question(bill)
    await till.do("POST", "/approvals/requests", asked)
    question = f"/approvals/requests/{asked['id']}"
    assert (await till.get(question))["state"] == "waiting"
    assert await place.phone.get("/approvals/waiting") == [], "a captain may not agree"
    assert (await place.phone.ask("POST", f"{question}/answer", {"agreed": True})).status_code == 409
    assert (await place.phone.ask("GET", question)).status_code == 404, "another device asked"
    assert await other_restaurant.office.get("/office/approvals") == []

    assert (await place.phone.sign_in(place.manager, "9876", "kitchen"))["status"] == "ok"
    for waiting in (await place.phone.get("/approvals/waiting"), await office.get("/office/approvals")):
        assert [(each["id"], each["askedBy"], each["reason"]) for each in waiting] == [
            (asked["id"], "Sunita Pawar", asked["reason"])
        ]
    await place.phone.do("POST", f"{question}/answer", {"agreed": True})
    answer = await till.get(question)
    assert (answer["state"], answer["by"]) == ("agreed", "Kavita Joshi")
    assert await office.get("/office/approvals") == []
    late = await office.ask("POST", f"/office/approvals/{asked['id']}/answer", {"agreed": False})
    assert late.status_code == 409

    given = {"X-Kosh-Approval": answer["approval"]}
    assert (await place.phone.ask("PUT", path, discount, **given)).status_code == 200, "a manager needs nobody"
    assert (await till.ask("PUT", path, {"discount": None})).status_code == 200
    assert (await till.ask("PUT", path, discount, **given)).status_code == 200
    line = (await office.get("/office/activity"))["lines"][0]
    assert "Kavita" in str(line)


async def test_an_owner_refuses_and_a_till_takes_it_back(place, admin):
    till, office = place.till, place.restaurant.office
    bill = await place.start("Dal")
    first, second, third = _question(bill), _question(bill), _question(bill)
    await till.do("POST", "/approvals/requests", first)
    await office.do("POST", f"/office/approvals/{first['id']}/answer", {"agreed": False})
    answer = await till.get(f"/approvals/requests/{first['id']}")
    assert (answer["state"], answer["by"], answer["approval"]) == ("refused", "Asha Rao", None)

    await till.do("POST", "/approvals/requests", second)
    await till.do("DELETE", f"/approvals/requests/{second['id']}")
    assert await office.get("/office/approvals") == []

    await till.do("POST", "/approvals/requests", third)
    await admin(
        f"update identity.approval_requests set asked_at = now() - interval '11 minutes' where id = '{third['id']}'"
    )
    assert await office.get("/office/approvals") == [], "nobody waits that long at a till"
