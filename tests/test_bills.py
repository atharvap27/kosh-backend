"""Bills from the first dish to the money, as the till and a captain's phone do it."""

import asyncio
import uuid

from tests.conftest import problem


async def test_from_the_first_dish_to_the_money(place):
    bill = await place.start("Dal", "Naan", "Naan")
    assert bill["number"] == "A1" and bill["token"] == "1"
    assert [(line["name"], line["quantity"], line["gst"]) for line in bill["lines"]] == [("Dal", 1, 5), ("Naan", 2, 5)]
    kot = await place.till.do("POST", f"/bills/{bill['id']}/kots", {})
    assert kot == {"number": 1, "items": [{"name": "Dal", "quantity": 1}, {"name": "Naan", "quantity": 2}]}
    # 300 + 5% GST.
    await problem(await place.till.ask("POST", f"/bills/{bill['id']}/payments", {"mode": "cash", "amount": 31600}))
    half = await place.pay(bill, 10000)
    assert half["paidAt"] is None
    done = await place.pay(bill, 21500)
    assert done["paidAt"] and done["paidBy"] == "Sunita Pawar"
    assert [each["id"] for each in await place.till.get("/bills?state=completed")] == [bill["id"]]
    assert await place.till.get("/bills?state=open") == []
    assert await place.till.get("/bills/next-number") == "A2"


async def test_an_unused_bill_gives_its_number_back(place):
    bill = await place.start("Dal")
    assert (
        await place.till.do("PUT", f"/bills/{bill['id']}/lines/{bill['lines'][0]['id']}/quantity", {"quantity": 0})
        is None
    )
    assert (await place.start("Naan"))["number"] == "A1"
    # A captain has no till, so the server gives the number.
    assert (await place.seat("T1", "Dal"))["number"] == "S1"


async def test_two_people_add_to_one_table_at_once(place):
    bill = await place.seat("T1")
    body = {"code": place.dishes["Dal"]}
    await asyncio.gather(
        *(
            device.do("POST", f"/bills/{bill['id']}/lines", body)
            for device in (place.till, place.phone)
            for _ in range(4)
        )
    )
    assert [line["quantity"] for line in (await place.till.get(f"/bills/{bill['id']}"))["lines"]] == [8]


async def test_a_double_tap_makes_one_kot_and_one_payment(place):
    bill, key = await place.start("Dal"), uuid.uuid4()
    answers = [await place.till.ask("POST", f"/bills/{bill['id']}/kots", {}, key=key) for _ in range(2)]
    assert answers[0].json() == answers[1].json()
    assert len(await place.kitchen.get("/kitchen/tickets")) == 1
    key, money = uuid.uuid4(), {"mode": "cash", "amount": 10000}
    await asyncio.gather(*(place.till.ask("POST", f"/bills/{bill['id']}/payments", money, key=key) for _ in range(2)))
    assert len((await place.till.get(f"/bills/{bill['id']}"))["payments"]) == 1


async def test_a_printed_bill_that_changes_gets_a_new_number(place):
    bill = await place.seat("T1", "Dal")
    await place.phone.do("POST", f"/bills/{bill['id']}/kots", {})
    await place.paper(bill)
    more = await place.phone.do("POST", f"/bills/{bill['id']}/lines", {"code": place.dishes["Naan"]})
    assert (bill["number"], more["number"]) == ("S1", "S2") and more["printedAt"] is None
    await place.paper(bill)
    # Higher than before: nobody has to agree. Now a dish is taken off.
    line = next(each for each in more["lines"] if each["name"] == "Dal")
    path, body = (
        f"/bills/{bill['id']}/lines/{line['id']}/cancel",
        {"quantity": 1, "reason": "Wrong dish", "wasted": True},
    )
    needs = await problem(await place.till.ask("POST", path, body), "needs-approval")
    assert (needs["action"], needs["subject"], needs["amount"]) == ("cancel-dish", bill["id"], 20000)
    agreed = await place.agree("cancel-dish", bill["id"], 20000)
    changed = (await place.till.ask("POST", path, body, **agreed)).json()
    # The manager agreed to this lower bill. What the till must know to ask for a manager by itself: not lower than that.
    naan = changed["leastTotal"]
    assert (await place.till.get(f"/bills/{bill['id']}"))["leastTotal"] == naan == 5300
    # Taking off still more needs another yes. The first one does not count twice.
    less = {"discount": {"kind": "percent", "value": 10, "reason": "Regular"}}
    await place.till.do("PUT", f"/bills/{bill['id']}/discount", less)
    needs = await problem(
        await place.till.ask("POST", "/prints", {"kind": "bill", "bill": bill["id"]}, **agreed), "needs-approval"
    )
    assert (needs["action"], needs["amount"]) == ("lower-bill", 600)
    agreed = await place.agree("lower-bill", bill["id"], needs["amount"])
    assert (await place.till.ask("POST", "/prints", {"kind": "bill", "bill": bill["id"]}, **agreed)).status_code == 200
    # The till made this change, so the new number is from the till's own series.
    printed = await place.till.get(f"/bills/{bill['id']}")
    assert (printed["number"], printed["leastTotal"]) == ("A1", None)


async def test_a_dish_that_was_never_served_needs_one_yes(place):
    """The captain takes it off after the bill was printed. Then the guests pay the rest at once."""
    bill = await place.seat("T1", "Dal", "Naan")
    await place.phone.do("POST", f"/bills/{bill['id']}/kots", {})
    await place.paper(bill)
    line = next(each for each in bill["lines"] if each["name"] == "Naan")
    body = {"quantity": 1, "reason": "Never served", "wasted": False}
    path = f"/bills/{bill['id']}/lines/{line['id']}/cancel"
    needs = await problem(await place.phone.ask("POST", path, body), "needs-approval")
    agreed = await place.agree("cancel-dish", bill["id"], needs["amount"], device=place.phone)
    left = (await place.phone.ask("POST", path, body, **agreed)).json()
    assert [each["name"] for each in left["lines"]] == ["Dal"]
    paid = await place.phone.do("POST", f"/bills/{bill['id']}/payments", {"mode": "cash", "amount": left["leastTotal"]})
    assert paid["paidAt"]


async def test_a_wrong_pin_and_a_cashier_cannot_agree(place):
    body = {"person": place.manager, "pin": "0000", "action": "discount", "subject": None, "amount": 0}
    assert (await place.till.do("POST", "/approvals", body))["status"] == "wrong"
    answer = await place.till.ask("POST", "/approvals", body | {"person": place.cashier, "pin": "1234"})
    assert answer.status_code == 403
    assert [each["name"] for each in await place.till.get("/till/approvers?action=discount")] == ["Kavita Joshi"]


async def test_a_large_discount_needs_a_manager(place):
    bill = await place.start("Dal")
    path = f"/bills/{bill['id']}/discount"
    small = {"discount": {"kind": "percent", "value": 10, "reason": "Regular"}}
    assert (await place.till.do("PUT", path, small))["discount"] == {
        "kind": "percent",
        "value": 10,
        "reason": "Regular",
    }
    large = {"discount": {"kind": "amount", "value": 5000, "reason": "Late food"}}
    await problem(await place.till.ask("PUT", path, large), "needs-approval")
    # Agreed to less than what is then asked for.
    await problem(
        await place.till.ask("PUT", path, large, **await place.agree("discount", bill["id"], 3000)), "needs-approval"
    )
    assert (
        await place.till.ask("PUT", path, large, **await place.agree("discount", bill["id"], 5000))
    ).status_code == 200


async def test_split_by_dish_after_printing(place):
    bill = await place.seat("T2", "Dal", "Naan", "Lassi")
    await place.till.do("POST", f"/bills/{bill['id']}/kots", {})
    await place.paper(bill)
    lines = {line["name"]: line["id"] for line in (await place.till.get(f"/bills/{bill['id']}"))["lines"]}
    groups = [
        [{"lineId": lines["Dal"], "quantity": 1}],
        [{"lineId": lines[each], "quantity": 1} for each in ("Naan", "Lassi")],
    ]
    first, second = await place.till.do("POST", f"/bills/{bill['id']}/split", {"groups": groups})
    assert (first["part"], second["part"], second["tableId"]) == ("A", "B", "T2")
    assert {first["number"], second["number"]} == {"A1", "A2"}
    ticket = (await place.kitchen.get("/kitchen/tickets"))[0]
    assert set(ticket["billIds"]) == {first["id"], second["id"]}
    # Both together are as much as before, so no manager is needed.
    await place.paper(first)
    await place.paper(second)


async def test_join_and_move_tables(place):
    one, two = await place.seat("T1", "Dal"), await place.seat("T2", "Naan")
    await place.phone.do("POST", f"/bills/{one['id']}/kots", {})
    joined = await place.phone.do("POST", f"/bills/{one['id']}/merge", {"bill": two["id"]})
    assert {line["name"] for line in joined["lines"]} == {"Dal", "Naan"} and joined["guests"] == 4
    assert (await place.kitchen.get("/kitchen/tickets"))[0]["place"] == "T2"
    await place.phone.do("POST", "/tables/T2/move", {"table": "T5"})
    moved = await place.till.get(f"/bills/{two['id']}")
    assert (moved["tableId"], moved["movedFrom"]) == ("T5", "T2")
    assert (await place.kitchen.get("/kitchen/tickets"))[0]["place"] == "T5"
    await place.seat("T1", "Dal")
    await problem(await place.phone.ask("POST", "/tables/T5/move", {"table": "T1"}))


async def test_the_kitchen_marks_dishes_and_the_captain_serves(place):
    bill = await place.seat("T1", "Dal", "Naan")
    await place.phone.do("POST", f"/bills/{bill['id']}/kots", {"when": "with-mains"})
    ticket = (await place.kitchen.get("/kitchen/tickets"))[0]
    assert (ticket["place"], ticket["from"], ticket["serve"]) == ("T1", "Pooja, 2 guests", "with-mains")
    dal, naan = [{"kot": 1, "lineId": line["id"]} for line in ticket["lines"]]
    await place.kitchen.do("POST", "/kitchen/lines/ready", {"lines": [dal]})
    lines = (await place.phone.get(f"/bills/{bill['id']}"))["lines"]
    assert [line["kitchen"] for line in lines] == ["ready", "cooking"]
    served = {"lines": [{"billId": bill["id"], "lineId": lines[0]["id"]}]}
    await place.phone.do("POST", "/kitchen/lines/served", served)
    await place.kitchen.do("POST", "/kitchen/lines/ready", {"lines": [naan]})
    assert (await place.kitchen.get("/kitchen/tickets"))[0]["finishedAt"]
    assert (await place.kitchen.get("/kitchen/summary"))["done"] == 1
    assert (await place.phone.get("/captain/shift"))["dishes"] == 1
    await place.kitchen.do("POST", "/kitchen/tickets/1/reopen")
    assert (await place.kitchen.get("/kitchen/tickets"))[0]["finishedAt"] is None
    # A captain may not mark dishes ready.
    assert (await place.phone.ask("POST", "/kitchen/lines/ready", {"lines": [dal]})).status_code == 403


async def test_bringing_back_a_ticket_after_a_dish_was_cancelled(place):
    """The till cancels a dish while the kitchen's "all ready" is still on its way."""
    bill = await place.seat("T1", "Dal", "Naan")
    await place.phone.do("POST", f"/bills/{bill['id']}/kots", {})
    dal, naan = [{"kot": 1, "lineId": line["id"]} for line in (await place.kitchen.get("/kitchen/tickets"))[0]["lines"]]
    line = next(each for each in (await place.till.get(f"/bills/{bill['id']}"))["lines"] if each["name"] == "Naan")
    body = {"quantity": 1, "reason": "Taking too long", "wasted": False}
    path = f"/bills/{bill['id']}/lines/{line['id']}/cancel"
    needs = await problem(await place.till.ask("POST", path, body), "needs-approval")
    agreed = await place.agree("cancel-dish", bill["id"], needs["amount"])
    await place.till.ask("POST", path, body, **agreed)
    await place.kitchen.do("POST", "/kitchen/lines/ready", {"lines": [dal, naan]})
    await place.kitchen.do("POST", "/kitchen/tickets/1/reopen")
    assert [each["kitchen"] for each in (await place.phone.get(f"/bills/{bill['id']}"))["lines"]] == ["cooking"]
    # A ticket that finished because the kitchen saw the cancelled dish comes back too.
    await place.kitchen.do("POST", "/kitchen/lines/ready", {"lines": [dal]})
    await place.kitchen.do("POST", "/kitchen/tickets/1/seen", {"lines": [naan["lineId"]]})
    assert (await place.kitchen.get("/kitchen/tickets"))[0]["finishedAt"]
    await place.kitchen.do("POST", "/kitchen/tickets/1/reopen")
    assert (await place.kitchen.get("/kitchen/tickets"))[0]["finishedAt"] is None


async def test_customers_dues_and_the_limit(place):
    person = await place.till.do("POST", "/till/customers", {"mobile": "98220 00199", "name": "Rohan Mehta"})
    assert (await place.till.do("POST", "/till/customers/find", {"mobile": "9822000199"}))["id"] == person["id"]
    bill = await place.start("Dal")
    await problem(await place.till.ask("POST", f"/bills/{bill['id']}/payments", {"mode": "later", "amount": 21000}))


async def test_by_hand_needs_proof(place):
    bill = await place.start("Dal")
    await problem(await place.till.ask("POST", f"/bills/{bill['id']}/payments", {"mode": "upi", "amount": 21000}))
    await problem(await place.till.ask("POST", f"/bills/{bill['id']}/payments", {"mode": "card", "amount": 21000}))
    assert (await place.pay(bill, 21000, "upi", reference="412345678901"))["paidAt"]


async def test_the_pdf(place):
    bill = await place.seat("T1", "Dal", "Naan")
    job = await place.paper(bill)
    answer = await place.till.ask("GET", f"/prints/{job['id']}/file")
    assert answer.content.startswith(b"%PDF") and "Counter%20-%20Bill%20S1.pdf" in answer.headers["Content-Disposition"]
