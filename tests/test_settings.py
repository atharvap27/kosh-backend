"""Settings in the Back office, and what they change at the till."""

import uuid

import pytest

from tests.conftest import problem


@pytest.fixture
async def office(place):
    return place.restaurant.office


async def test_the_outlet_and_its_hours(place, office):
    page = await office.get("/office/settings/outlet")
    settings = page["settings"]
    assert (page["tables"], page["areas"], page["isFirst"], page["hasCodes"]) == (6, 1, True, False)
    assert settings["hours"] == [{"days": "Every day", "opens": "12:00", "closes": "23:00", "pickup": "22:30"}]
    assert settings["dayEndsAt"] is None
    late = {"days": "Every day", "opens": "18:00", "closes": "03:30", "pickup": "03:00"}
    await office.do("PUT", "/office/settings/outlet", settings | {"name": "Kothrud", "hours": [late]})
    outlets = await office.get("/office/outlets")
    # Two hours after closing, because it closes later than 3 am.
    assert (outlets["current"]["name"], outlets["dayEndsAt"]) == ("Kothrud", "05:30")
    await office.do("PUT", "/office/settings/outlet", settings | {"hours": [late], "dayEndsAt": "07:00"})
    assert (await office.get("/office/outlets"))["dayEndsAt"] == "07:00"
    for wrong in ([late | {"pickup": "04:00"}], [late | {"days": "Friday to Sunday"}]):
        await problem(await office.ask("PUT", "/office/settings/outlet", settings | {"hours": wrong}))


async def test_the_google_link_is_one_of_google(place, office):
    settings = (await office.get("/office/settings/outlet"))["settings"]
    assert settings["googleLink"] == ""
    for link in (
        "https://g.page/r/x/review",
        "https://search.google.com/local/writereview?placeid=x",
        "https://maps.app.goo.gl/x",
    ):
        await office.do("PUT", "/office/settings/outlet", settings | {"googleLink": link})
    # A Back office that was open since before does not know the link, and keeps it.
    await office.do(
        "PUT", "/office/settings/outlet", {name: settings[name] for name in settings if name != "googleLink"}
    )
    assert (await office.get("/office/settings/outlet"))["settings"]["googleLink"] == "https://maps.app.goo.gl/x"
    for wrong in (
        "javascript:alert(1)",
        "http://g.page/r/x",
        "https://evil.example/g.page/",
        "https://google.com.evil.example/x",
        "https://g.page",
    ):
        answer = await office.ask("PUT", "/office/settings/outlet", settings | {"googleLink": wrong})
        await problem(answer, "wrong-input")
    assert (await office.get("/office/activity"))["lines"][0]["what"] == "Changed in Settings: Google review link"


async def test_how_a_bill_looks(place, office):
    page = await office.get("/office/settings/bill")
    assert page["sample"] is None and page["settings"]["gst"] == "5%, no input credit"
    await problem(await office.ask("GET", "/office/settings/bill/sample"))
    wanted = page["settings"] | {
        "prefix": "KTH/26-27",
        "rounding": "Down to a whole rupee",
        "gst": "18%, with input credit",
    }
    await office.do("PUT", "/office/settings/bill", wanted)
    bill = await place.start("Naan")
    # ₹50 and 18%.
    assert bill["lines"][0]["gst"] == 18
    await place.pay(bill, 5900)
    page = await office.get("/office/settings/bill")
    assert page["settings"] == wanted and page["sample"]["id"] == bill["id"]
    assert (await office.ask("GET", "/office/settings/bill/sample")).content.startswith(b"%PDF")
    await office.do("POST", "/office/outlets", {"id": str(uuid.uuid4()), "name": "Baner"})
    await problem(await office.ask("POST", "/office/outlets", {"id": str(uuid.uuid4()), "name": "baner"}))
    baner = next(each for each in (await office.get("/office/outlets"))["all"] if each["name"] == "Baner")
    await office.do("PUT", "/office/outlets/chosen", {"id": baner["id"]})
    assert (await office.get("/office/outlets"))["isNew"] is True
    refusal = await problem(await office.ask("PUT", "/office/settings/bill", wanted))
    assert "own" in refusal["detail"]


async def test_each_printer_gets_its_own_slip(place, office):
    page = await office.get("/office/printers")
    assert page["printers"] == [] and "Tandoor" in page["stations"]

    def printer(name, prints="kots", station=None):
        return {"id": str(uuid.uuid4()), "name": name, "connection": "Wi-Fi", "prints": prints, "station": station}

    counter, fry = printer("Front desk", "bills"), printer("Hot kitchen", station="Curry & fry")
    for each in (counter, fry, printer("Clay oven", station="Tandoor")):
        await office.do("POST", "/office/printers", each)
    await problem(await office.ask("POST", "/office/printers", printer("front DESK")))
    bill = await place.start("Dal")
    kot = await place.till.do("POST", f"/bills/{bill['id']}/kots", {})
    names = []
    for body in ({"kind": "bill", "bill": bill["id"]}, {"kind": "kot", "number": kot["number"], "printer": "kitchen"}):
        job = await place.till.do("POST", "/prints", body)
        file = await place.till.ask("GET", f"/prints/{job['id']}/file")
        assert file.content.startswith(b"%PDF")
        names.append(file.headers["Content-Disposition"].split("''")[1].split("%20-")[0])
    assert names == ["Front%20desk", "Hot%20kitchen"]
    assert (await office.ask("GET", f"/office/printers/{fry['id']}/test")).content.startswith(b"%PDF")
    await office.do("DELETE", f"/office/printers/{fry['id']}")
    assert (await office.ask("GET", f"/office/printers/{fry['id']}/test")).status_code == 404
    assert len((await office.get("/office/printers"))["printers"]) == 2


async def test_ways_to_pay_reach_the_till(place, office):
    settings = (await office.get("/office/settings/payments"))["settings"]
    assert settings["on"]["later"] is True and settings["accountant"] == ""
    path = "/office/settings/payments"
    nothing = settings | {"on": dict.fromkeys(settings["on"], False)}
    await problem(await office.ask("PUT", path, nothing))
    await problem(await office.ask("PUT", path, settings | {"upiId": ""}))
    ways = settings["on"] | {"card": False, "later": False}
    changed = settings | {"on": ways, "discountLimit": 5, "accountant": "9822000171", "onlineCharge": 1.5}
    await office.do("PUT", path, changed)
    assert (await office.get(path))["settings"] == changed
    counter = await place.till.get("/till/settings")
    assert (counter["ways"], counter["laterLimit"], counter["discountLimit"]) == (["upi", "cash"], None, 5)


async def test_the_owner_agrees_at_the_till_with_their_pin(place, office):
    await office.do("PUT", "/office/pin", {"pin": "2468"})
    people = await place.till.get("/till/approvers?action=discount")
    owner = next(person for person in people if person["role"] == "Owner")
    body = {"person": owner["id"], "pin": "2468", "action": "discount", "subject": None, "amount": 0}
    assert (await place.till.do("POST", "/approvals", body))["status"] == "ok"


async def test_a_plan_costs_nothing_yet(place, office):
    plan = await office.get("/office/plan")
    assert (plan["name"], plan["outlets"], plan["price"]) == ("Free trial", 1, 0)
    assert next(each for each in plan["usage"] if each["name"] == "Devices") == {
        "name": "Devices",
        "used": 3,
        "limit": 3,
    }
    await office.do("PUT", "/office/plan", {"name": "One outlet"})
    assert (await office.get("/office/plan"))["price"] == 299900
    await problem(await office.ask("PUT", "/office/plan", {"name": "Free trial"}))
