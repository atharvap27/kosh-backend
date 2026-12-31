import uuid


async def test_a_new_restaurant_starts_empty_and_is_set_up(restaurant):
    office = restaurant.office
    setup = await office.get("/setup")
    assert (setup["dishes"], setup["areas"], setup["devices"], setup["staff"], setup["done"]) == ([], [], [], [], [])
    details = setup["details"] | {
        "name": "Tadka Two",
        "outlet": "Baner",
        "gstin": "27ABCDE1234F1Z5",
        "gstOnFood": "18%, with input credit",
    }
    await office.do("PUT", "/setup/details", details)
    await office.do("POST", "/setup/steps/restaurant")
    owner = await office.get("/office/session")
    assert (owner["restaurant"], owner["outlet"], owner["stepsLeft"]) == (
        "Tadka Two",
        "Baner",
        ["menu", "tables", "devices", "staff", "payments"],
    )
    assert (await office.get("/setup"))["details"] == details


async def test_how_guests_pay_is_the_last_step_and_may_stay_empty(restaurant):
    office = restaurant.office
    assert (await office.get("/setup"))["payments"] == {"upiId": "", "googleLink": "", "razorpay": None}
    link = "https://g.page/r/coconut-leaf/review"
    await office.do("PUT", "/setup/payments", {"upiId": "asha@okhdfc", "googleLink": link})
    assert (await office.get("/setup"))["payments"] == {"upiId": "asha@okhdfc", "googleLink": link, "razorpay": None}
    page = await office.get("/office/settings/payments")
    assert page["settings"]["on"] == {"upi": True, "cash": True, "card": False, "online": False, "later": False}
    assert (await office.get("/office/settings/outlet"))["settings"]["googleLink"] == link
    # Without a UPI ID nobody can pay by UPI. Cash works from the start.
    await office.do("PUT", "/setup/payments", {"upiId": "", "googleLink": ""})
    page = await office.get("/office/settings/payments")
    assert (page["settings"]["on"]["upi"], page["settings"]["on"]["cash"], page["settings"]["upiId"]) == (
        False,
        True,
        "",
    )
    await office.do("POST", "/setup/steps/payments")
    assert "payments" in (await office.get("/setup"))["done"]


async def test_dishes_get_their_numbers_letters_and_gst(restaurant):
    office = restaurant.office
    cashier = await restaurant.add_person("Cashier", "1234")
    till = await restaurant.pair()
    await till.sign_in(cashier, "1234")
    names = ["Paneer Tikka", "Paneer Toast", "Chai"]
    ids = [str(uuid.uuid4()) for _ in names]
    for dish, name in zip(ids, names, strict=True):
        await office.do(
            "POST", "/setup/dishes", {"id": dish, "name": name, "category": "All", "price": 25000, "food": "veg"}
        )
    menu = await till.get("/menu")
    assert [(each["code"], each["letters"], each["gst"]) for each in menu] == [
        (101, "PT", 0),
        (102, "PTO", 0),
        (103, "CHA", 0),
    ]
    details = (await office.get("/setup"))["details"] | {"gstin": "27ABCDE1234F1Z5"}
    await office.do("PUT", "/setup/details", details)
    assert {each["gst"] for each in await till.get("/menu")} == {5}
    await office.do("PUT", "/setup/details", details | {"gstOnFood": "18%, with input credit"})
    assert {each["gst"] for each in await till.get("/menu")} == {18}
    await office.do("PUT", "/setup/details", details | {"gstOnFood": "Composition scheme"})
    assert {each["gst"] for each in await till.get("/menu")} == {0}
    await office.do("DELETE", f"/setup/dishes/{ids[0]}")
    assert [each["name"] for each in await till.get("/menu")] == names[1:]
    assert (await office.get("/office/counts")) == {
        "dishes": 2,
        "dishesOut": 0,
        "staff": 1,
        "customers": 0,
        "runningOut": 0,
        "working": 1,
        "scheduledPosts": 0,
        "ideas": 0,
    }


async def test_tables_follow_their_areas_and_keep_their_codes(restaurant):
    office = restaurant.office
    one, two = str(uuid.uuid4()), str(uuid.uuid4())

    async def save(*areas):
        await office.do(
            "PUT", "/setup/areas", [dict(zip(("id", "name", "letter", "tables"), area, strict=True)) for area in areas]
        )
        return {each["table"]: each["link"] for each in await office.do("POST", "/tables/qr-codes", {})}

    before = await save((one, "Hall", "T", 3), (two, "Roof", "R", 2))
    assert list(before) == ["T1", "T2", "T3", "R1", "R2"]
    assert len(set(before.values())) == 5
    # Swapping letters keeps each QR code with its table.
    after = await save((one, "Hall", "R", 3), (two, "Roof", "T", 2))
    assert (after["R1"], after["T2"]) == (before["T1"], before["R2"])
    fewer = await save((one, "Hall", "R", 1))
    assert fewer == {"R1": before["T1"]}
    # Someone is still typing: no letter yet, or one that is taken.
    assert list(await save((one, "Hall", "R", 1), (two, "", "", 4))) == ["R1"]
    assert list(await save((one, "Hall", "R", 1), (two, "", "R", 4))) == ["R1"]
    new = {each["table"]: each["link"] for each in await office.do("POST", "/tables/qr-codes", {"makeNew": True})}
    assert new["R1"] != fewer["R1"]


async def test_one_mobile_number_for_one_person(restaurant):
    body = {"name": "Imran", "role": "Cashier", "mobile": "98220 00111", "pin": "2345"}
    await restaurant.office.do("PUT", f"/people/{uuid.uuid4()}", body)
    answer = await restaurant.office.ask("PUT", f"/people/{uuid.uuid4()}", body | {"name": "Other"})
    assert (answer.status_code, answer.json()["detail"]) == (409, "Imran has this mobile number.")
    answer = await restaurant.office.ask("PUT", f"/people/{uuid.uuid4()}", body | {"mobile": "", "pin": None})
    assert answer.json()["detail"] == "A new person needs a PIN."


async def test_the_demo_restaurant_loads_once(database):
    """The test database starts without past sales, like a demo restaurant from before there were any."""
    from kosh import billing, customers
    from kosh.core.context import Context
    from kosh.counter import here
    from kosh.demo.ids import demo_id
    from kosh.demo.load import load
    from kosh.settings import get_settings

    counting = (
        "select (select count(*) from menu.dishes) as dishes, (select count(*) from floor.tables) as tables,"
        " (select count(*) from identity.people) as people, (select count(*) from customers.customers) as customers,"
        " (select sum(points) from customers.points_entries) as points, (select count(*) from billing.bills) as bills,"
        " (select count(*) from billing.credit_notes) as credit_notes, (select count(*) from cash.day_reports) as reports"
    )
    for _ in range(2):
        assert await load(get_settings()) == "The demo restaurant is already there."
        async with database.transaction(demo_id("restaurant")) as tx:
            counts = await tx.one(counting)
        assert (counts.dishes, counts.tables, counts.people) == (42, 16, 15)
        assert (counts.customers, counts.points, counts.reports) == (49, 2687, 62)
        # Up to six days at the end of the file are too late, so that weekdays fit.
        assert 9000 < counts.bills <= 10180 and 80 < counts.credit_notes < 130

    async with database.transaction(demo_id("restaurant")) as tx:
        context = Context(tx, restaurant=demo_id("restaurant"), outlet=demo_id("outlet", "main"))
        today = await here(context)
        days = await tx.all("select day, sum(total)::bigint as total from billing.sales_entries where outlet_id = :id group by 1 order by 1", id=context.outlet)  # fmt: skip
        assert today.day == today.opening_day and (today.day - days[-1].day).days == 1 and len(days) >= 91
        # Saturdays are the best days.
        sums = {weekday: sum(row.total for row in days[-91:] if row.day.weekday() == weekday) for weekday in range(7)}
        assert max(sums, key=sums.__getitem__) == 5
        reports = {row.day: row.sales for row in await tx.all("select day, sales from cash.day_reports where outlet_id = :id", id=context.outlet)}  # fmt: skip
        assert reports == {row.day: row.total for row in days[-31:]}
        groups = {
            row.name: row.group_name
            for row in await customers.people.everyone(context, "Asia/Kolkata", today.opening_day)
        }
        assert (groups["Vikram Salvi"], groups["Leela Nair"], groups["Rohan Mehta"]) == ("Regular", "Not seen lately", "New")  # fmt: skip
        # The next bill comes from another till, and no till ever gets this letter again.
        letters = await tx.all("select distinct letter from billing.number_series where kind = 'bill'")
        assert [row.letter for row in letters] == ["Z"]
        assert await billing.next_number(context, today.series(uuid.uuid4())) == "A1"


async def test_the_demo_menu_is_the_sample_menu(database):
    """Butter chicken has its usual price here and a lower one in Baner, where there is no rogan josh."""
    from kosh import menu
    from kosh.core.context import Context
    from kosh.demo.ids import demo_id

    async with database.transaction(demo_id("restaurant")) as tx:
        context = Context(tx, restaurant=demo_id("restaurant"))
        here = {
            row.code: row
            for row in await menu.sold_now(context, demo_id("outlet", "main"), "Asia/Kolkata", with_gst=True)
        }
        baner = {
            row.code: row
            for row in await menu.sold_now(context, demo_id("outlet", "baner"), "Asia/Kolkata", with_gst=True)
        }
    assert (here[301].price, here[301].letters, here[301].gst) == (39000, "BC", 500)
    assert baner[301].price < here[301].price
    assert 304 in here
    assert 304 not in baner
    assert [size["price"] for size in here[106].sizes] == [32000, 58000]
