"""A till, a captain and the kitchen without a connection. Nothing is lost, nothing counts twice, and what is odd is marked."""

import datetime
import time
import uuid

import pytest

from kosh.counter import catching_up
from tests.conftest import problem
from tests.offline_till import OfflineTill

HOUR = 3_600_000


@pytest.fixture
async def alone(place):
    return await OfflineTill.of(place)


async def checks(place):
    """What the owner reads under "Needs you"."""
    today = datetime.datetime.now(datetime.UTC).date()
    days = f"from={today}&to={today}&beforeFrom={today}&beforeTo={today}"
    page = await place.restaurant.office.get(f"/office/dashboard?{days}")
    if page is None:
        # The dashboard begins with the first sale.
        bill = await place.start("Lassi", device=place.phone)
        await place.phone.do("POST", f"/bills/{bill['id']}/payments", {"mode": "cash", "amount": 8400, "proof": {}})
        page = await place.restaurant.office.get(f"/office/dashboard?{days}")
    return page["checks"]


async def test_a_whole_bill_without_a_connection(place, alone):
    bill = alone.start("Dal", "Naan", "Naan")
    alone.cook(bill)
    alone.add(bill, "Lassi")
    alone.print(bill)
    total = alone.pay(bill)
    answer = await alone.send()
    assert (answer["last"], answer["setAside"], answer["removed"]) == (alone.last, [], False)
    assert sorted(answer["kots"].values()) == [1, 2]
    (saved,) = await place.till.get("/bills?state=completed")
    assert (saved["id"], saved["number"]) == (bill["id"], "A1")
    assert [(line["id"], line["quantity"]) for line in saved["lines"]] == [
        (line["id"], line["quantity"]) for line in bill["lines"]
    ]
    assert [payment["amount"] for payment in saved["payments"]] == [total]
    assert await checks(place) == []


async def test_sent_twice_it_counts_once(place, alone):
    alone.pay(alone.start("Dal"))
    await alone.send()
    # The answer got lost, so the till sends everything again.
    alone.sent = 0
    answer = await alone.send()
    assert (answer["last"], answer["setAside"]) == (alone.last, [])
    (saved,) = await place.till.get("/bills?state=completed")
    assert len(saved["payments"]) == 1 and len(await place.kitchen.get("/kitchen/tickets")) == 1


async def test_changes_come_in_their_order(place, alone):
    bill = alone.start("Dal")
    alone.add(bill, "Naan")
    alone.pay(bill)
    body = {"now": round(time.time() * 1000), "oldest": alone.line[0]["number"], "commands": alone.line[1:]}
    # One is missing, so the server asks for it and does nothing else.
    assert (await place.till.do("POST", "/sync", body))["last"] == alone.line[0]["number"] - 1
    await alone.send(most=1)
    assert len(await place.till.get("/bills?state=completed")) == 1
    # A till that has lost its older changes goes on all the same.
    alone.last += 50
    late = alone.start("Dal")
    await place.till.do("POST", "/sync", body | {"oldest": alone.last, "commands": alone.line[-1:]})
    assert [each["id"] for each in await place.till.get("/bills?state=open")] == [late["id"]]


async def test_one_change_that_cannot_be_read_does_not_stop_the_others(place, alone, admin_rows):
    alone.start("Dal")
    alone.do("add_dish", {"bill": "nonsense"}, {"code": "?", "cardLast4": "1234"})
    alone.do("explode")
    alone.line[-1]["id"] = "not an id"
    bill = alone.start("Naan")
    answer = await alone.send()
    assert len(answer["setAside"]) == 2
    assert bill["id"] in [each["id"] for each in await place.till.get("/bills?state=open")]
    kept = await admin_rows(
        f"select content, problem from core.set_aside where device_id = '{alone.device}' order by number"
    )
    assert [each.content["what"] for each in kept] == ["add_dish", "explode"] and "cardLast4" not in str(kept)
    alone.sent = 0
    await alone.send()
    assert len(await admin_rows(f"select 1 from core.set_aside where device_id = '{alone.device}'")) == 2


# ---------- the kitchen
async def test_tickets_that_came_late(place, alone):
    alone.at = lambda: round(time.time() * 1000) - HOUR
    told, forgotten = alone.start("Dal"), alone.start("Naan")
    kots = [alone.cook(told), alone.cook(forgotten)]
    alone.do("tell_kitchen", {"kot": kots[0]})
    await alone.send()
    tickets = {each["id"]: each for each in await place.kitchen.get("/kitchen/tickets")}
    assert tickets[kots[0]]["toldAt"] and not tickets[kots[0]]["late"]
    assert tickets[kots[1]]["late"] and not tickets[kots[1]]["toldAt"]
    assert tickets[kots[1]]["sentAt"] < time.time() * 1000 - HOUR + 60_000


async def test_a_request_for_a_bill_that_was_paid_meanwhile_troubles_nobody(place, admin_rows):
    phone = await OfflineTill.of(place, place.phone, person=place.captain)
    bill = await place.start("Lassi")
    phone.do("ask_for_bill", {"bill": bill["id"]})
    phone.do("stop_asking_for_bill", {"bill": bill["id"]})
    phone.do("ask_for_bill", {"bill": bill["id"]})
    await place.till.do("POST", f"/bills/{bill['id']}/payments", {"mode": "cash", "amount": 8400, "proof": {}})
    assert (await phone.send())["setAside"] == []
    assert await admin_rows(f"select 1 from core.checks where subject_id = '{bill['id']}'") == []


async def test_the_kitchen_screen_and_a_captain_catch_up(place):
    bill = await place.seat("T1", "Dal")
    kot = await place.phone.do("POST", f"/bills/{bill['id']}/kots", {})
    (ticket,) = await place.kitchen.get("/kitchen/tickets")
    screen = await OfflineTill.of(
        place, place.kitchen, person=(await place.kitchen.get("/kitchen/session"))["staff"]["id"]
    )
    screen.do("mark_ready", {}, {"lines": [{"kot": kot["number"], "lineId": ticket["lines"][0]["id"]}]})
    await screen.send()
    phone = await OfflineTill.of(place, place.phone, person=place.captain)
    assert phone.copy["series"] == [] and phone.copy["dues"] == {}
    order = phone.start("Naan", table="T2", numbered=False)
    phone.cook(order)
    await phone.send()
    found = {each["tableId"]: each for each in await place.till.get("/bills?state=open")}
    assert found["T1"]["lines"][0]["kitchen"] == "ready" and found["T1"]["number"] == "S1"
    assert found["T2"]["number"] == "S2" and found["T2"]["captain"] == "Pooja Kale"
    assert await checks(place) == []


# ---------- people
async def test_signing_in_and_agreeing_without_a_connection(place, alone, restaurant):
    second = await restaurant.add_person("Cashier", "4321", "Ravi More")
    # The device learns the PIN form of a new person with its next copy.
    alone.copy = await place.till.get("/till/copy")
    key = "k" * 43
    alone.by = second
    alone.do("sign_in", {}, {"person": second, "key": key, "proof": alone.proof(second, "4321", ["sign-in", key])})
    bill = alone.start("Dal")
    alone.cook(bill)
    body = {"quantity": 1, "reason": "Ordered by mistake", "wasted": True, "left": 0}
    alone.do(
        "cancel_dish",
        {"bill": bill["id"], "line": bill["lines"][0]["id"]},
        body,
        approvals=[alone.agreed("cancel-dish", 20000)],
    )
    assert (await alone.send())["setAside"] == []
    assert await checks(place) == []
    place.till.http.headers["X-Kosh-Session"] = key
    assert (await place.till.get("/till/session"))["session"]["staff"]["name"] == "Ravi More"
    agreed = [line for line in (await place.restaurant.office.get("/office/activity"))["lines"] if line["agreedBy"]]
    assert [(line["agreedBy"].split()[0], line["agreedOffline"]) for line in agreed] == [("Kavita", True)]


async def test_a_manager_who_agreed_online_is_not_shown_as_offline(place, alone, admin_rows):
    """The server counts wrong PINs whenever it can. The change itself comes a moment later, from the till's line."""
    bill = alone.start("Dal")
    alone.cook(bill)
    await alone.send()
    approval = (await place.agree("cancel-dish", bill["id"], 20000))["X-Kosh-Approval"]
    parts = [approval, "cancel-dish", "20000"]
    given = {"id": approval, "person": place.manager, "action": "cancel-dish", "amount": 20000}
    body = {"quantity": 1, "reason": "Ordered by mistake", "wasted": True, "left": 0}
    line = {"bill": bill["id"], "line": bill["lines"][0]["id"]}
    alone.do("cancel_dish", line, body, approvals=[given | {"proof": alone.proof(place.manager, "9876", parts)}])
    assert (await alone.send())["setAside"] == [] and await checks(place) == []
    rows = await admin_rows(
        "select was_offline, used_at is not null as used from identity.approvals where id = '" + approval + "'"
    )
    assert [(row.was_offline, row.used) for row in rows] == [(False, True)]
    assert not any(line["agreedOffline"] for line in (await place.restaurant.office.get("/office/activity"))["lines"])


async def test_what_was_not_allowed_is_marked(place, alone):
    bill = alone.start("Dal")
    alone.cook(bill)
    wrong = alone.agreed("cancel-dish", 20000) | {"proof": "0" * 64}
    body = {"quantity": 1, "reason": "Wrong dish", "wasted": True, "left": 0}
    alone.do("cancel_dish", {"bill": bill["id"], "line": bill["lines"][0]["id"]}, body, approvals=[wrong])
    # Someone who never signed in at this till.
    alone.by = place.captain
    other = alone.start("Naan")
    assert (await alone.send())["setAside"] == []
    found = {each["sale"]: each for each in await checks(place)}
    assert found.keys() == {bill["id"], other["id"]} and {each["kind"] for each in found.values()} == {"not-allowed"}
    # The owner reads who did it, and where.
    assert found[bill["id"]]["by"] != found[other["id"]]["by"]
    assert found[bill["id"]]["till"] == found[other["id"]]["till"] != ""
    # Both changes happened all the same.
    assert [each["lines"] for each in await place.till.get("/bills?state=open") if each["id"] == bill["id"]] == [[]]


async def test_a_proof_works_only_for_what_it_was_made(place, alone):
    approval = alone.agreed("cancel-dish", 100)
    bill = alone.start("Dal")
    alone.cook(bill)
    body = {"quantity": 1, "reason": "x", "wasted": False, "left": 0}
    alone.do(
        "cancel_dish",
        {"bill": bill["id"], "line": bill["lines"][0]["id"]},
        body,
        approvals=[approval | {"amount": 20000}],
    )
    await alone.send()
    assert [each["kind"] for each in await checks(place)] == ["not-allowed"]


# ---------- two devices, one table
async def test_dishes_from_both_stay(place, alone):
    bill = await place.seat("T1", "Dal")
    alone.do(
        "add_dish",
        {"bill": bill["id"]},
        {"code": place.dishes["Naan"], "line": str(uuid.uuid4()), "price": 5000, "gst": 5},
    )
    await place.phone.do("POST", f"/bills/{bill['id']}/lines", {"code": place.dishes["Lassi"]})
    await alone.send()
    assert [line["name"] for line in (await place.till.get(f"/bills/{bill['id']}"))["lines"]] == [
        "Dal",
        "Lassi",
        "Naan",
    ]
    assert await checks(place) == []


async def test_a_paid_bill_stays_and_the_rest_gets_its_own(place, alone, restaurant):
    second = await restaurant.pair()
    await second.sign_in(place.cashier, "1234")
    bill = alone.start("Dal", table="T1")
    await alone.send()
    other = await OfflineTill.of(place, second)
    paid = {**bill, "lines": [dict(line) for line in bill["lines"]], "number": other.number(bill["id"])}
    other.pay(paid)
    # Meanwhile the captain adds a dish, and the first till adds another one.
    await place.phone.do("POST", f"/bills/{bill['id']}/lines", {"code": place.dishes["Lassi"]})
    await other.send()
    alone.add(bill, "Naan")
    await alone.send()
    (done,) = await place.till.get("/bills?state=completed")
    assert [line["name"] for line in done["lines"]] == ["Dal"]
    (rest,) = await place.till.get("/bills?state=open")
    assert (rest["tableId"], [line["name"] for line in rest["lines"]]) == ("T1", ["Lassi", "Naan"])
    assert {each["kind"] for each in await checks(place)} == {"changed-twice"}


async def test_both_printed_and_both_took_money(place, alone, restaurant, admin_rows):
    second = await restaurant.pair()
    await second.sign_in(place.cashier, "1234")
    bill = alone.start("Dal", table="T1")
    await alone.send()
    other = await OfflineTill.of(place, second)
    theirs = {**bill, "lines": [dict(line) for line in bill["lines"]], "number": other.number(bill["id"])}
    for till, paper in ((other, theirs), (alone, bill)):
        till.print(paper)
        till.pay(paper)
    await other.send()
    await alone.send()
    (done,) = await place.till.get("/bills?state=completed")
    assert done["number"] == "B1" and sum(payment["amount"] for payment in done["payments"]) == 21000
    assert "paid-twice" in {each["kind"] for each in await checks(place)}
    numbers = await admin_rows(
        f"select short, state from billing.bill_numbers where order_id = '{bill['id']}' order by short"
    )
    assert [tuple(each) for each in numbers] == [("A1", "cancelled"), ("B1", "used")]
    for till in (alone, other):
        await till.beat()
    assert "missing-bill" not in {each["kind"] for each in await checks(place)}


async def test_both_seated_guests_at_one_table(place, alone):
    await place.seat("T3", "Dal")
    alone.start("Naan", table="T3")
    await alone.send()
    assert [each["tableId"] for each in await place.till.get("/bills?state=open")] == ["T3", "T3"]
    assert [each["kind"] for each in await checks(place)] == ["changed-twice"]


async def test_a_dish_cancelled_twice_counts_once(place, alone):
    bill = await place.seat("T1", "Dal", "Dal")
    await place.phone.do("POST", f"/bills/{bill['id']}/kots", {})
    (line,) = (await place.till.get(f"/bills/{bill['id']}"))["lines"]
    cancel = f"/bills/{bill['id']}/lines/{line['id']}/cancel"
    why = {"quantity": 1, "reason": "Wrong dish", "wasted": False}
    alone.do(
        "cancel_dish",
        {"bill": bill["id"], "line": line["id"]},
        why | {"left": 1},
        approvals=[alone.agreed("cancel-dish", 20000)],
    )
    assert (
        await place.till.ask("POST", cancel, why, **(await place.agree("cancel-dish", bill["id"], 20000)))
    ).is_success
    await alone.send()
    assert [each["quantity"] for each in (await place.till.get(f"/bills/{bill['id']}"))["lines"]] == [1]


async def test_taking_over_from_a_till_that_does_not_answer(place, alone, restaurant, admin):
    bill = alone.start("Dal", table="T1")
    await alone.send()
    second = await restaurant.pair()
    await second.sign_in(place.cashier, "1234")
    assert (await second.get(f"/bills/{bill['id']}"))["offlineTill"] is None
    await admin(f"update identity.devices set last_seen_at = now() - interval '10 minutes' where id = '{alone.device}'")
    assert (await second.get(f"/bills/{bill['id']}"))["offlineTill"]["name"] == "Till 1"
    path = f"/bills/{bill['id']}/take-over"
    assert (await problem(await second.ask("POST", path), "needs-approval"))["action"] == "take-over"
    agreed = await place.agree("take-over", bill["id"], device=second)
    taken = (await second.ask("POST", path, **agreed)).json()
    assert taken["offlineTill"] is None and taken["number"] == "S1"
    # The first till printed it after all, under its own number.
    alone.print(bill)
    await alone.send()
    assert (await second.get(f"/bills/{bill['id']}"))["number"] == "A1"


# ---------- numbers and days
async def test_a_bill_that_never_came(place, alone, admin_rows):
    alone.pay(alone.start("Dal"))
    await alone.send()
    for _ in range(3):
        # Somebody cleared the browser while these bills were waiting.
        alone.number(str(uuid.uuid4()))
    alone.pay(alone.start("Naan"))
    await alone.send()
    await alone.beat(waiting=1)
    assert await checks(place) == []
    await alone.beat()
    await alone.beat()
    found = await checks(place)
    assert [(each["kind"], each["bill"], each["till"]) for each in found] == [
        ("missing-bill", f"A{n}", "Till 1") for n in (2, 3, 4)
    ]
    assert found[0]["details"]["after"] < found[0]["details"]["before"]
    office, today = place.restaurant.office, str(datetime.datetime.now(datetime.UTC).date())
    answers = [f"/office/checks/{each['id']}/answer" for each in found]
    await problem(await office.ask("POST", answers[0], {"answer": "look-again"}))
    await problem(await office.ask("POST", answers[0], {"answer": "was-printed"}))
    await office.do("POST", answers[0], {"answer": "was-printed", "paper": {"total": 84000, "day": today, "gst": 5}})
    await office.do("POST", answers[1], {"answer": "never-printed"})
    assert [each["bill"] for each in await checks(place)] == ["A4"]
    (bill,) = await admin_rows("select b.* from billing.bills b join billing.bill_numbers n on n.id = b.number_id"
                               f" where b.outlet_id = (select outlet_id from identity.devices where id = '{alone.device}') and n.short = 'A2'")  # fmt: skip
    assert (bill.taxable, bill.cgst, bill.sgst, bill.round_off, bill.total) == (80000, 2000, 2000, 0, 84000)
    await alone.beat()
    assert len(await checks(place)) == 1


async def test_bills_of_a_day_that_was_closed(place, alone):
    bill = alone.start("Dal")
    alone.at = lambda: round(time.time() * 1000) - 2000
    alone.pay(bill)
    day = (await place.till.get("/till/copy"))["lastClosed"]
    assert day is None
    await place.till.sign_in(place.manager, "9876")
    await place.till.do("PUT", "/day/cash-count", {"value": 500, "pieces": 4})
    report = await place.till.do("POST", "/day/close")
    closed = (await place.till.get("/till/copy"))["lastClosed"]
    for command in alone.line:
        command["day"] = closed
    await alone.send()
    late = (await place.restaurant.office.get(f"/office/reports/z/{closed}"))["late"]
    assert [(each["number"], each["till"], each["amount"]) for each in late] == [("A1", "Till 1", 21000)]
    assert report["total"] == 0 and [each["kind"] for each in await checks(place)] == ["late"]


async def test_the_new_financial_year(place, alone):
    """From 30 March to 2 April without a connection."""
    copy = alone.copy["series"][0]
    alone.series.append(copy | {"year": "31-32", "before": copy["before"].replace(copy["year"], "31-32"), "last": 0})
    bill, later = alone.start("Dal"), {"lines": [], "table": None, "token": "2", "id": str(uuid.uuid4())}
    alone.pay(bill)
    later["number"] = alone.number(later["id"], year=1)
    first = alone._choice(later, "Naan")
    alone.do("start_bill", {}, {"id": later["id"], "kind": "takeaway", "first": first, "token": "2"}, [later["number"]])
    await alone.send()
    numbers = {
        each["number"] for state in ("open", "completed") for each in await place.till.get(f"/bills?state={state}")
    }
    assert numbers == {"A1"} and later["number"]["text"].startswith(copy["before"].replace(copy["year"], "31-32"))


async def test_a_clock_that_is_an_hour_wrong(place, alone):
    alone.at = lambda: round(time.time() * 1000) + HOUR
    bill = alone.start("Dal")
    body = {"now": alone.at(), "oldest": alone.line[0]["number"], "commands": alone.line}
    await place.till.do("POST", "/sync", body)
    found = await checks(place)
    assert [(each["kind"], each["till"], each["details"]["minutes"]) for each in found] == [
        ("wrong-clock", "Till 1", 60)
    ]
    saved = await place.till.get(f"/bills/{bill['id']}")
    assert saved["openedAt"] <= time.time() * 1000 + 1000


# ---------- devices
async def test_a_removed_till_may_send_what_waits_and_nothing_else(place, alone, restaurant):
    bill = alone.start("Dal")
    alone.pay(bill)
    await alone.beat(waiting=5)
    (till, *_) = [each for each in await restaurant.office.get("/office/devices") if each["id"] == alone.device]
    assert till["waitingBills"] == 5
    await restaurant.office.do("DELETE", f"/office/devices/{alone.device}")
    await problem(await place.till.ask("GET", "/menu"), "not-paired")
    await problem(await place.till.ask("GET", "/till/copy"), "not-paired")
    assert (await alone.send())["removed"] is True
    assert [each["id"] for each in await place.phone.get("/bills?state=completed")] == [bill["id"]]
    assert (await alone.beat())["removed"] is True
    await problem(
        await place.till.ask("POST", "/till/heartbeat", {"now": 1, "waiting": 0, "waitingBills": 0}), "not-paired"
    )
    assert await checks(place) == []


async def test_a_till_that_never_came_back(place, alone, database, admin):
    await alone.beat(waiting=2)
    await admin(
        f"update identity.devices set reported_at = now() - interval '2 days', last_seen_at = now() - interval '2 days' where id = '{alone.device}'"
    )
    await catching_up.look_at_silent(database)
    await catching_up.look_at_silent(database)
    assert [(each["kind"], each["till"]) for each in await checks(place)] == [("device-removed", "Till 1")]


async def test_a_device_keeps_only_what_it_may_know(place, alone):
    names = {each["person"]["name"]: each for each in alone.copy["people"]}
    assert set(names) == {"Kavita Joshi", "Sunita Pawar", "Pooja Kale"}
    phone = await place.phone.get("/till/copy")
    assert {each["person"]["name"] for each in phone["people"]} == {"Kavita Joshi", "Pooja Kale", "Ramesh Yadav"}
    both = [
        next(each["expected"] for each in people if each["person"]["name"] == "Pooja Kale")
        for people in (alone.copy["people"], phone["people"])
    ]
    assert both[0] != both[1]
    # The tax code of restaurant service is on every bill, also if the owner never typed one.
    assert {each["hsn"] for each in alone.copy["dishes"]} == {"996331"}


async def test_a_restored_backup_gets_the_changes_again(place, alone, admin):
    alone.pay(alone.start("Dal"))
    await alone.send()
    first = alone.line[0]["number"]
    alone.pay(alone.start("Naan"))
    await alone.send()
    # The server lost its last changes, so it knows less than the till.
    assert (await alone.beat())["last"] == alone.last
    await admin(f"delete from core.commands where device_id = '{alone.device}' and number >= {first + 2}")
    assert (await alone.beat())["last"] == first + 1


async def test_five_hundred_changes_in_a_minute(place, alone):
    for _ in range(100):
        bill = alone.start("Dal", "Naan")
        alone.cook(bill)
        alone.print(bill)
        alone.pay(bill)
    assert len(alone.line) == 500
    started = time.monotonic()
    await alone.send()
    assert time.monotonic() - started < 60
    assert len(await place.till.get("/bills?state=completed")) == 100
    await alone.beat()
    assert await checks(place) == []
