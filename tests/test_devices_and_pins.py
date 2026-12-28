import asyncio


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
