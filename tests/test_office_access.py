"""Managers in the Back office, and the list of who did what."""

import re
from pathlib import Path

from kosh.counter.activity import WORDS
from tests.conftest import problem
from tests.test_sales import BOTH, DAYS


async def let_in(place, person, *, allowed=True):
    return await place.restaurant.office.ask("PUT", f"/people/{person}/office-access", {"allowed": allowed})


async def manager_signs_in(place, mobile):
    browser = place.restaurant.browser("office")
    assert await browser.do("POST", "/office/codes", {"mobile": mobile}) is True
    code = place.restaurant.phones.codes[mobile]
    assert await browser.do("POST", "/office/session", {"code": code}) == {"status": "ok"}
    return browser


async def test_a_manager_sees_what_the_role_allows_until_the_owner_ends_it(place):
    office, stranger = place.restaurant.office, place.restaurant.browser("office")
    mobile = f"8{place.restaurant.mobile[1:]}"
    refusal = await problem(await let_in(place, place.manager))
    assert "mobile number" in refusal["detail"]
    kavita = {"name": "Kavita Joshi", "role": "Manager", "mobile": mobile, "pin": None}
    await office.do("PUT", f"/people/{place.manager}", kavita)
    assert await stranger.do("POST", "/office/codes", {"mobile": mobile}) is False
    await problem(await let_in(place, place.cashier))
    assert (await let_in(place, place.manager)).is_success
    people = {person["name"]: person for person in await office.get("/office/people")}
    assert (people["Kavita Joshi"]["opensOffice"], people["Sunita Pawar"]["opensOffice"]) == (True, False)

    manager = await manager_signs_in(place, mobile)
    me = await manager.get("/office/session")
    assert (me["name"], me["role"], me["stepsLeft"]) == ("Kavita Joshi", "Manager", [])
    assert "sales.see" in me["rights"] and "menu.edit" not in me["rights"]
    await manager.get(f"/office/sales?{DAYS}")
    assert len((await manager.get("/office/outlets"))["all"]) == 1
    for method, path, body in (
        ("GET", f"/office/outlets/overview?{BOTH}", None),
        ("GET", "/office/activity", None),
        ("GET", "/office/settings/payments", None),
        ("PUT", f"/people/{place.cashier}/pin", {"pin": "1111"}),
        ("PUT", f"/people/{place.cashier}/office-access", {"allowed": True}),
        ("GET", "/setup", None),
    ):
        await problem(await manager.ask(method, path, body), "not-allowed")

    # A new mobile number ends the old way in, and so does another role.
    await office.do("PUT", f"/people/{place.manager}", kavita | {"mobile": f"7{mobile[1:]}"})
    assert await manager.get("/office/session") is None
    manager = await manager_signs_in(place, f"7{mobile[1:]}")
    assert (await let_in(place, place.manager, allowed=False)).is_success
    assert await manager.get("/office/session") is None
    assert (await manager.ask("GET", f"/office/sales?{DAYS}")).status_code == 401
    assert await stranger.do("POST", "/office/codes", {"mobile": f"7{mobile[1:]}"}) is False


async def test_moving_someone_to_another_outlet_signs_them_out(place):
    import uuid

    office, baner = place.restaurant.office, str(uuid.uuid4())
    await office.do("POST", "/office/outlets", {"id": baner, "name": "Baner"})
    sunita = {"name": "Sunita Pawar", "role": "Cashier", "mobile": "", "pin": None}
    await office.do("PUT", f"/people/{place.cashier}", sunita | {"outlet": baner})
    assert (await place.till.ask("GET", "/bills?state=open")).status_code == 401
    assert "Sunita Pawar" not in [person["name"] for person in await place.till.get("/till/people")]
    unknown = await office.ask("PUT", f"/people/{place.cashier}", sunita | {"outlet": str(uuid.uuid4())})
    assert unknown.status_code == 404


async def test_the_owner_reads_who_did_what(place):
    office = place.restaurant.office
    bill = await place.start("Dal", "Naan")
    await place.till.do("POST", f"/bills/{bill['id']}/kots", {})
    path = f"/bills/{bill['id']}/lines/{bill['lines'][1]['id']}/cancel"
    why = {"quantity": 1, "reason": "Ordered by mistake", "wasted": False}
    needs = await problem(await place.till.ask("POST", path, why), "needs-approval")
    agreed = await place.agree("cancel-dish", bill["id"], needs["amount"])
    assert (await place.till.ask("POST", path, why, **agreed)).is_success
    page = await office.get("/office/activity")
    line = page["lines"][0]
    assert line["what"].startswith("Cancelled 1 Naan, Takeaway ") and line["what"].endswith(". Ordered by mistake")
    assert (line["who"], line["agreedBy"], line["place"]) == ("Sunita Pawar", "Kavita Joshi", "Till 1")
    assert {"Added Sunita Pawar, Cashier", "Till 1 was connected", "Started with Kosh"} <= {
        each["what"] for each in page["lines"]
    }
    dishes = await office.get("/office/activity?group=dishes")
    assert [each["id"] for each in dishes["lines"]] == [line["id"]]
    older = await office.get(f"/office/activity?before={line['id']}")
    assert [each["id"] for each in older["lines"]] == [each["id"] for each in page["lines"][1:]]


def test_every_action_has_its_words():
    """Whoever writes a new kind of line into the audit log also has to say how it reads."""
    code = "".join(path.read_text(encoding="utf-8") for path in Path("kosh").rglob("*.py"))
    written = set(re.findall(r"\.note\(\s*context,\s*\"([a-z.-]+)\"", code)) | {"bill.voided", "bill.refunded"}
    # These come with the next parts of phase 4.
    assert written <= set(WORDS), written - set(WORDS)
