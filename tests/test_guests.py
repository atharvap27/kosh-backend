"""Guests who order on their own phones: at a table, and for pickup. J7 of the plan, and what goes wrong on the way."""

import asyncio
import re
import time
import uuid

import pytest

from kosh.api import live as live_api
from kosh.core import live
from kosh.counter import online
from kosh.payments import gateway, refunds
from kosh.settings import get_settings
from tests.conftest import problem

MOBILE = "9811122233"
MINUTE = 60_000
OPEN = (
    "update restaurants.opening_hours set opens = (now() at time zone 'Asia/Kolkata' - interval '2 hours')::time(0),"
    " closes = (now() at time zone 'Asia/Kolkata' + interval '8 hours')::time(0),"
    " last_pickup = (now() at time zone 'Asia/Kolkata' + interval '7 hours')::time(0) where outlet_id = '{outlet}'"
)


class Guests:
    """The tables' codes and the pickup website of one restaurant."""

    def __init__(self, place, browser, admin):
        self.place, self.browser, self.admin = place, browser, admin

    async def open(self):
        self.outlet = (await self.place.restaurant.office.get("/office/outlets"))["current"]["id"]
        await self.admin(OPEN.format(outlet=self.outlet))
        await self.admin(
            "update restaurants.outlet_settings set ways_to_pay = '{upi,cash,card,online}', online_charge = 200"
            f" where outlet_id = '{self.outlet}'"
        )
        return self

    async def codes(self):
        answer = await self.place.restaurant.office.do("POST", "/tables/qr-codes", {"makeNew": False})
        return {each["table"]: each["link"].split("/t/")[1] for each in answer}

    async def sit(self, table="T1", phone=None):
        phone = phone or self.browser("guest")
        found = await phone.do("POST", "/guest/scan", {"code": (await self.codes())[table]})
        phone.http.headers["X-Kosh-Visit"] = found["visit"]
        return phone

    def dish(self, name, quantity=1, **more):
        return {"code": self.place.dishes[name], "quantity": quantity, **more}

    async def order(self, phone, *names, note=""):
        await phone.do("POST", "/guest/visit/orders", {"dishes": [self.dish(name) for name in names], "note": note})
        return (await phone.get("/guest/visit"))["waiting"][0]["id"]

    async def wish(self, phone, *names, mobile=MOBILE, at=None):
        await phone.do("POST", "/guest/pickup/phone")
        times = (await phone.get("/guest/restaurant"))["pickup"]["times"]
        dishes = [self.dish(name) for name in names]
        return {"dishes": dishes, "note": "", "name": "Rohan Mehta", "mobile": mobile, "askedFor": at or times[0]}

    async def pay(self, phone, *names, **more):
        """Orders for pickup and pays on the test page."""
        number = await phone.do("POST", "/guest/pickup/drafts", await self.wish(phone, *names, **more))
        request = await phone.do("POST", f"/guest/pickup/drafts/{number}/payment-requests")
        await phone.ask("POST", request["upiLink"].removeprefix("/api") + "/received")
        return number, request

    async def answer(self, number, what="accept", body=None):
        body = (
            body if body is not None else {"readyAt": None} if what == "accept" else {"reason": "Kitchen is too busy"}
        )
        return await self.place.till.do("POST", f"/orders/{number}/{what}", body)


@pytest.fixture
async def guests(place, browser, admin, monkeypatch):
    found = await Guests(place, browser, admin).open()
    monkeypatch.setattr(get_settings(), "pickup_outlet", uuid.UUID(found.outlet))
    return found


# ---------- at a table
async def test_a_guest_orders_and_the_counter_says_yes(guests, place):
    guest = await guests.sit("T3")
    empty = await guest.get("/guest/visit")
    assert (empty["table"], empty["bills"], empty["waiting"], empty["paid"]) == ("T3", [], [], None)
    number = await guests.order(guest, "Dal", "Naan", note="No onion")
    assert number == "QR-1"
    # The kitchen has nothing yet.
    assert await place.kitchen.get("/kitchen/tickets") == []
    incoming = await place.till.get("/orders/incoming")
    assert [(each["id"], each["tableId"], each["note"]) for each in incoming["orders"]] == [("QR-1", "T3", "No onion")]

    accepted = await guests.answer(number)
    assert [item["name"] for item in accepted["kot"]["items"]] == ["Dal", "Naan"]
    ticket = (await place.kitchen.get("/kitchen/tickets"))[0]
    assert "3" in ticket["place"] and ticket["lines"][0]["details"] == "No onion"
    seen = await guest.get("/guest/visit")
    assert (
        seen["waiting"] == [] and seen["acceptedAt"] and [bill["id"] for bill in seen["bills"]] == [accepted["billId"]]
    )

    # A second order joins the same bill.
    second = await guests.answer(await guests.order(guest, "Lassi"))
    assert second["billId"] == accepted["billId"]
    bill = await place.till.get(f"/bills/{accepted['billId']}")
    assert (bill["kind"], bill["tableId"], [line["name"] for line in bill["lines"]]) == ("dine-in", "T3", ["Dal", "Naan", "Lassi"])  # fmt: skip


async def test_a_double_tap_is_one_order(guests, place):
    guest, key = await guests.sit(), uuid.uuid4()
    body = {"dishes": [guests.dish("Dal")], "note": ""}
    answers = await asyncio.gather(*(guest.ask("POST", "/guest/visit/orders", body, key=key) for _ in range(3)))
    assert {each.status_code for each in answers} == {204}
    assert len((await place.till.get("/orders/incoming"))["orders"]) == 1


async def test_two_people_answer_at_once(guests, place):
    number = await guests.order(await guests.sit(), "Dal")
    yes, no = await asyncio.gather(
        place.till.ask("POST", f"/orders/{number}/accept", {"readyAt": None}),
        place.till.ask("POST", f"/orders/{number}/reject", {"reason": "Closing soon"}),
    )
    assert sorted([yes.status_code, no.status_code])[1] == 409 and min(yes.status_code, no.status_code) != 409
    late = no if yes.is_success else yes
    done = "accepted" if yes.is_success else "rejected"
    assert late.json()["detail"] == f"Sunita has already {done} the order of table 1."
    assert len(await place.kitchen.get("/kitchen/tickets")) == (1 if yes.is_success else 0)


async def test_a_dish_ran_out_meanwhile(guests, place):
    guest = await guests.sit()
    number = await guests.order(guest, "Dal", "Naan")
    dal = place.dishes["Dal"]
    # A dish that is not on the order stays.
    await guests.answer(number, "reject", {"reason": "A dish is out of stock", "out": [dal, place.dishes["Lassi"]]})
    refused = (await guest.get("/guest/visit"))["refused"]
    assert refused["answer"] == refused["answer"] | {
        "accepted": False,
        "reason": "A dish is out of stock",
        "out": [dal],
    }
    menu = {dish["code"]: dish["outSince"] for dish in (await guest.get("/guest/menu"))["dishes"]}
    assert menu[dal] and not menu[place.dishes["Lassi"]]
    again = await guest.ask("POST", "/guest/visit/orders", {"dishes": [guests.dish("Dal")], "note": ""})
    await problem(again, "dish-out")
    await guest.do("POST", f"/guest/orders/{number}/seen")
    assert (await guest.get("/guest/visit"))["refused"] is None


async def test_the_guest_left_and_orders_from_home(guests, place, admin):
    guest = await guests.sit("T2")
    bill = (await guests.answer(await guests.order(guest, "Dal")))["billId"]
    total = 21000
    await place.pay({"id": bill}, total)
    seen = await guest.get("/guest/visit")
    assert seen["paid"]["id"] == bill and seen["bills"] == []
    # The next guests at this table are nobody's business.
    await place.seat("T2", "Lassi")
    assert (await guest.get("/guest/visit"))["bills"] == []
    await admin("update floor.table_visits set ends_at = now() where ends_at < now() + interval '31 minutes'")
    await problem(await guest.ask("POST", "/guest/visit/orders", {"dishes": [guests.dish("Dal")]}), "visit-over")
    await problem(await guest.ask("GET", "/guest/visit"), "visit-over")


async def test_an_old_window_has_to_scan_again(guests):
    guest = await guests.sit("T1")
    old = guest.http.headers["X-Kosh-Visit"]
    await guests.sit("T4", guest)
    assert (await guest.get("/guest/visit"))["table"] == "T4"
    guest.http.headers["X-Kosh-Visit"] = old
    await problem(await guest.ask("GET", "/guest/visit"), "visit-over")


async def test_new_codes_stop_the_old_ones(guests, place, browser):
    old = (await guests.codes())["T1"]
    guest = await guests.sit("T1")
    await place.restaurant.office.do("POST", "/tables/qr-codes", {"makeNew": True})
    assert await browser("guest").do("POST", "/guest/scan", {"code": old}) is None
    await problem(await guest.ask("GET", "/guest/visit"), "visit-over")


async def test_whoever_guesses_codes_is_stopped(guests, browser):
    phone = browser("guest")
    for _ in range(20):
        assert await phone.do("POST", "/guest/scan", {"code": "guess"}) is None
    assert (await phone.ask("POST", "/guest/scan", {"code": "guess"})).status_code == 429


async def test_guests_move_to_another_table(guests, place):
    guest = await guests.sit("T1")
    await guests.answer(await guests.order(guest, "Dal"))
    waiting = await guests.order(guest, "Naan")
    await guest.do("POST", "/guest/visit/waiter-call", {"need": "water"})
    await place.till.do("POST", "/tables/T1/move", {"table": "T5"})
    seen = await guest.get("/guest/visit")
    assert (seen["table"], len(seen["bills"]), seen["call"]["tableId"]) == ("T5", 1, "T5")
    assert (await place.till.get("/orders/incoming"))["orders"][0]["tableId"] == "T5"
    await guests.answer(waiting)
    assert len((await guest.get("/guest/visit"))["bills"][0]["lines"]) == 2


async def test_the_table_sees_what_the_kitchen_has_and_no_more(guests, place):
    customer = await place.till.do("POST", "/till/customers", {"mobile": "9812345670", "name": "Meera Iyer"})
    bill = await place.seat("T1", "Dal")
    await place.till.do("PUT", f"/bills/{bill['id']}/customer", {"customer": customer["id"]})
    await place.phone.do("POST", f"/bills/{bill['id']}/kots", {})
    await place.phone.do("POST", f"/bills/{bill['id']}/lines", {"code": place.dishes["Naan"]})
    guest = await guests.sit("T1")
    answer = await guest.ask("GET", "/guest/visit")
    seen = answer.json()
    assert seen["waiter"] == "Pooja" and seen["bills"][0]["customer"]["name"] == "Meera"
    assert [line["name"] for line in seen["bills"][0]["lines"]] == ["Dal"]
    assert not any(secret in answer.text for secret in ("9812345670", "Iyer", "Kale", "Sunita"))
    # Not while the captain still adds dishes.
    assert await guest.do("POST", "/guest/visit/bill-request", {"payBy": "upi"}) is False
    await place.phone.do("POST", f"/bills/{bill['id']}/kots", {})
    assert await guest.do("POST", "/guest/visit/bill-request", {"payBy": "upi"}) is True
    asked = (await place.till.get(f"/bills/{bill['id']}"))["asked"]
    assert (asked["by"], asked["payBy"]) == (None, "upi")


async def test_guests_pay_their_bill_on_their_own_phone(guests, place):
    bill = await place.seat("T1", "Dal")
    await place.phone.do("POST", f"/bills/{bill['id']}/kots", {})
    path = f"/guest/visit/bills/{bill['id']}/payment-requests"
    guest, neighbour = await guests.sit("T1"), await guests.sit("T2")
    await problem(await guest.ask("POST", path), "not-asked")
    assert await guest.do("POST", "/guest/visit/bill-request", {"payBy": "upi", "tip": 2000}) is True
    assert (await neighbour.ask("POST", path)).status_code == 404
    request = await guest.do("POST", path)
    assert request["isByHand"] is False
    state = f"/guest/visit/payment-requests/{request['id']}"
    assert (await guest.get(state))["status"] == "waiting"
    assert (await neighbour.ask("GET", state)).status_code == 404
    forged = {"payment": "pay_x", "signature": "0" * 64}
    assert (await guest.ask("POST", state + "/checkout", forged)).status_code == 400
    gateway.simulate(f"sim_{request['id'].replace('-', '')}", "received")
    async with asyncio.timeout(10):
        while (await guest.get(state))["status"] != "received":
            await asyncio.sleep(0.3)
    [payment] = (paid := await place.till.get(f"/bills/{bill['id']}"))["payments"]
    assert paid["paidAt"] and (payment["mode"], payment["tip"]) == ("upi", 2000)
    assert (await guest.get("/guest/visit"))["paid"]["id"] == bill["id"]


async def test_calls_for_a_waiter(guests, place):
    guest = await guests.sit("T6")
    await guest.do("POST", "/guest/visit/waiter-call", {"need": "water"})
    await guest.do("POST", "/guest/visit/waiter-call", {"need": "clean"})
    [call] = await place.phone.get("/waiter-calls")
    assert (call["tableId"], call["need"]) == ("T6", "clean")
    await place.phone.do("POST", f"/waiter-calls/{call['id']}/done")
    await place.till.do("POST", f"/waiter-calls/{call['id']}/done")
    assert (await guest.get("/guest/visit"))["call"] is None
    await guest.do("POST", "/guest/visit/waiter-call", {"need": "other"})
    await guest.do("DELETE", "/guest/visit/waiter-call")
    assert await place.till.get("/waiter-calls") == []


async def test_limits_and_closed_doors(guests, place, admin):
    guest = await guests.sit()
    for _ in range(4):
        await guests.order(guest, "Dal")
    body = {"dishes": [guests.dish("Dal")]}
    await problem(await guest.ask("POST", "/guest/visit/orders", body), "too-many")
    other = await guests.sit("T2")
    await place.till.do("PUT", "/orders/paused", {"paused": True})
    assert (await other.get("/guest/restaurant"))["paused"] is True
    await problem(await other.ask("POST", "/guest/visit/orders", body), "paused")
    await place.till.do("PUT", "/orders/paused", {"paused": False})
    await admin(
        "update restaurants.opening_hours set opens = (now() at time zone 'Asia/Kolkata' + interval '1 hour')::time(0)"
        f" where outlet_id = '{guests.outlet}'"
    )
    await problem(await other.ask("POST", "/guest/visit/orders", body), "closed")


async def test_accepted_by_mistake(guests, place):
    guest = await guests.sit()
    first = (await guests.answer(await guests.order(guest, "Dal")))["billId"]
    number = await guests.order(guest, "Dal", "Naan")
    await guests.answer(number)
    await place.till.do("POST", "/orders/last-accepted/undo")
    assert [line["quantity"] for line in (await place.till.get(f"/bills/{first}"))["lines"]] == [1]
    assert (await guest.get("/guest/visit"))["waiting"][0]["id"] == number
    # The guest's second try is accepted again, and only then ends on the bill.
    await guests.answer(number)
    assert sum(line["quantity"] for line in (await place.till.get(f"/bills/{first}"))["lines"]) == 3


# ---------- captains
async def _second_captain(place):
    arjun, phone = (
        await place.restaurant.add_person("Captain", "4567", "Arjun Thapa"),
        await place.restaurant.pair("Captain"),
    )
    await phone.sign_in(arjun, "4567", "kitchen")
    return phone


async def test_any_captain_accepts_and_the_table_stays_with_its_own(guests, place):
    bill, arjun = await place.seat("T2", "Dal"), await _second_captain(place)
    number = await guests.order(await guests.sit("T2"), "Naan")
    for phone in (place.phone, arjun):
        assert [each["id"] for each in (await phone.get("/orders/incoming"))["orders"]] == [number]
    answers = await asyncio.gather(
        *(phone.ask("POST", f"/orders/{number}/accept", {"readyAt": None}) for phone in (place.phone, arjun))
    )
    assert sorted(each.status_code for each in answers) == [200, 409]
    first = "Pooja" if answers[0].is_success else "Arjun"
    late = next(each for each in answers if not each.is_success)
    assert late.json()["detail"] == f"{first} has already accepted the order of table 2."
    seen = await place.till.get(f"/bills/{bill['id']}")
    assert (seen["captain"], [line["name"] for line in seen["lines"]]) == ("Pooja Kale", ["Dal", "Naan"])
    assert len(await place.kitchen.get("/kitchen/tickets")) == 1
    assert (await arjun.get("/orders/incoming"))["orders"] == []
    log = (await place.restaurant.office.get("/office/activity?group=other"))["lines"][0]
    assert (log["who"].split()[0], log["what"]) == (first, "Accepted the order of table 2, ₹53")


async def test_a_captain_who_accepts_for_a_free_table_looks_after_it(guests, place):
    guest = await guests.sit("T3")
    number = await guests.order(guest, "Dal")
    bill = (await place.phone.do("POST", f"/orders/{number}/accept", {"readyAt": None}))["billId"]
    assert (await place.till.get(f"/bills/{bill}"))["captain"] == "Pooja Kale"
    # By mistake: the table is nobody's again.
    await place.phone.do("POST", "/orders/last-accepted/undo")
    assert (await place.till.get("/orders/incoming"))["orders"][0]["id"] == number
    # The counter accepts, which gives the table no captain. The next captain who accepts gets it.
    bill = (await guests.answer(number))["billId"]
    assert (await place.till.get(f"/bills/{bill}"))["captain"] is None
    number = await guests.order(guest, "Naan")
    await place.phone.do("POST", f"/orders/{number}/accept", {"readyAt": None})
    assert (await place.till.get(f"/bills/{bill}"))["captain"] == "Pooja Kale"


async def test_a_captain_rejects_and_the_dish_is_out(guests, place):
    guest = await guests.sit("T4")
    number, naan = await guests.order(guest, "Naan"), place.dishes["Naan"]
    await place.phone.do("POST", f"/orders/{number}/reject", {"reason": "A dish is out of stock", "out": [naan]})
    refused = (await guest.get("/guest/visit"))["refused"]
    assert refused["answer"]["reason"] == "A dish is out of stock"
    assert next(dish for dish in await place.till.get("/menu") if dish["code"] == naan)["outSince"]
    log = (await place.restaurant.office.get("/office/activity?group=other"))["lines"][0]
    assert log["what"] == "Rejected the order of table 4, ₹53. A dish is out of stock"


async def test_pickup_stays_at_the_counter(guests, place):
    number, _ = await guests.pay(guests.browser("guest"), "Dal")
    assert (await place.phone.get("/orders/incoming"))["orders"] == [], "nor its customer's number"
    for what, body in (("accept", {"readyAt": None}), ("reject", {"reason": "Closing soon"})):
        assert (await place.phone.ask("POST", f"/orders/{number}/{what}", body)).status_code == 403
    # The same person at the till may, but cannot take it back on the phone.
    await place.till.sign_in(place.captain, "3456")
    await guests.answer(number)
    await problem(await place.phone.ask("POST", "/orders/last-accepted/undo"))
    await place.till.do("POST", "/orders/last-accepted/undo")


# ---------- pickup
async def test_a_paid_pickup_order(guests, place):
    guest = guests.browser("guest")
    number, request = await guests.pay(guest, "Dal", "Naan")
    # 250 rupees, 2% for paying online and 5% GST, in whole rupees.
    assert number == "K-1001"
    assert (await guest.get(f"/guest/pickup/payment-requests/{request['id']}"))["status"] == "received"
    [order] = (await place.till.get("/orders/incoming"))["orders"]
    assert (order["prepaid"], order["onlineCharge"], order["mobile"]) == (True, 500, MOBILE)
    times = await place.till.get(f"/orders/{number}/pickup-times")
    assert times["suggested"] in times["choices"] and times["suggested"] >= order["askedFor"]
    accepted = await guests.answer(number, body={"readyAt": times["suggested"]})
    bill = await place.till.get(f"/bills/{accepted['billId']}")
    assert (bill["token"], bill["kind"], bill["readyAt"]) == (number, "pickup", times["suggested"])
    assert [(each["mode"], each["amount"]) for each in bill["payments"]] == [("online", 26800)]
    assert bill["customer"]["name"] == "Rohan Mehta" and bill["paidAt"] is None
    [mine] = await guest.get("/guest/pickup/orders")
    assert mine["answer"]["accepted"] and mine["bill"]["id"] == bill["id"]
    # Handed over. Nothing is left to pay.
    done = await place.pay(bill, 0, "online")
    assert done["paidAt"] and await guest.get("/guest/pickup/orders") == []


async def test_only_the_phone_that_ordered_sees_the_order(guests):
    guest, stranger = guests.browser("guest"), guests.browser("guest")
    number, request = await guests.pay(guest, "Dal")
    await guests.wish(stranger, "Dal")
    assert await stranger.get(f"/guest/pickup/orders/{number}") is None
    assert await stranger.get("/guest/pickup/orders") == []
    assert (await stranger.ask("GET", f"/guest/pickup/payment-requests/{request['id']}")).status_code == 404
    assert (await stranger.ask("POST", f"/guest/pickup/drafts/{number}/payment-requests")).status_code == 404
    assert await guests.browser("guest").get(f"/guest/pickup/orders/{number}") is None


async def test_the_counter_sees_a_pickup_order_only_once_it_is_paid(guests, place):
    guest = guests.browser("guest")
    wish = await guests.wish(guest, "Dal")
    first = await guest.do("POST", "/guest/pickup/drafts", wish)
    assert await guest.do("POST", "/guest/pickup/drafts", wish) == first
    assert await guest.get("/guest/pickup/orders") == []
    assert (await place.till.get("/orders/incoming"))["orders"] == []
    # The guest pays at pickup instead.
    placed = await guest.do("POST", "/guest/pickup/orders", wish)
    [order] = (await place.till.get("/orders/incoming"))["orders"]
    assert (order["id"], order["prepaid"], order["onlineCharge"]) == (placed, False, 0) and placed != first


async def test_a_refused_order_is_paid_back_once(guests, place, database):
    guest = guests.browser("guest")
    number, _ = await guests.pay(guest, "Dal")
    await guests.answer(number, "reject")
    refused = await guest.get(f"/guest/pickup/orders/{number}")
    assert refused["answer"]["refundNumber"] == "RF-0001"
    await refunds.look_at_open(database)
    assert await _refunds(guests) == [("RF-0001", "done", 21400)]
    await guest.do("POST", f"/guest/orders/{number}/seen")
    assert await guest.get("/guest/pickup/orders") == []


async def test_nobody_answers_for_five_minutes(guests, place, database, admin):
    guest = guests.browser("guest")
    paid, _ = await guests.pay(guest, "Dal")
    unpaid = await guest.do("POST", "/guest/pickup/orders", await guests.wish(guest, "Naan"))
    at_table = await guests.order(await guests.sit(), "Lassi")
    await online.give_up(database)
    assert len((await place.till.get("/orders/incoming"))["orders"]) == 3
    await admin(
        "update orders.order_requests set placed_at = placed_at - interval '5 minutes', answer_by = answer_by - interval '5 minutes'"
        f" where outlet_id = '{guests.outlet}'"
    )
    await asyncio.gather(online.give_up(database), online.give_up(database))
    # Only money goes back by itself. The others still wait for an answer.
    assert {each["id"] for each in (await place.till.get("/orders/incoming"))["orders"]} == {unpaid, at_table}
    answer = (await guest.get(f"/guest/pickup/orders/{paid}"))["answer"]
    assert (answer["reason"], answer["refundNumber"]) == ("Nobody answered", "RF-0001")
    await problem(await place.till.ask("POST", f"/orders/{paid}/accept", {"readyAt": None}))
    assert len(await _refunds(guests)) == 1


async def test_paid_twice_goes_back_once(guests, place):
    guest = guests.browser("guest")
    wish = await guests.wish(guest, "Dal")
    number = await guest.do("POST", "/guest/pickup/drafts", wish)
    two = [await guest.do("POST", f"/guest/pickup/drafts/{number}/payment-requests") for _ in range(2)]
    for request in two:
        await guest.ask("POST", request["upiLink"].removeprefix("/api") + "/received")
    assert await _refunds(guests) == [("RF-0001", "done", 21400)]
    bill = (await guests.answer(number))["billId"]
    assert len((await place.till.get(f"/bills/{bill}"))["payments"]) == 1


async def test_paid_after_giving_up_goes_back(guests, place, database, admin):
    guest = guests.browser("guest")
    number = await guest.do("POST", "/guest/pickup/drafts", await guests.wish(guest, "Dal"))
    request = await guest.do("POST", f"/guest/pickup/drafts/{number}/payment-requests")
    await admin(
        f"update orders.order_requests set created_at = now() - interval '1 hour' where outlet_id = '{guests.outlet}'"
    )
    await online.give_up(database)
    await guest.ask("POST", request["upiLink"].removeprefix("/api") + "/received")
    answer = (await guest.get(f"/guest/pickup/orders/{number}"))["answer"]
    assert not answer["accepted"] and answer["refundNumber"] == "RF-0001"
    assert (await place.till.get("/orders/incoming"))["orders"] == []


async def test_a_paid_order_accepted_by_mistake(guests, place):
    guest = guests.browser("guest")
    number, _ = await guests.pay(guest, "Dal")
    bill = (await guests.answer(number))["billId"]
    await place.till.do("POST", "/orders/last-accepted/undo")
    assert (await place.till.ask("GET", f"/bills/{bill}")).status_code == 404
    assert (await place.till.get("/orders/incoming"))["orders"][0]["id"] == number
    await guests.answer(number, "reject")
    assert await _refunds(guests) == [("RF-0001", "done", 21400)]


async def test_what_the_phone_says_about_money_and_time_does_not_count(guests, place, admin):
    guest = guests.browser("guest")
    wish = await guests.wish(guest, "Dal")
    for more in ({"total": 100}, {"dishes": [guests.dish("Dal") | {"unitPrice": 1}]}, {"dishes": []}):
        assert (await guest.ask("POST", "/guest/pickup/orders", wish | more)).status_code == 422
    for late in (0, int(time.time() * 1000), wish["askedFor"] + 5 * MINUTE, wish["askedFor"] + 100 * 24 * 60 * MINUTE):
        await problem(await guest.ask("POST", "/guest/pickup/orders", wish | {"askedFor": late}), "time-gone")
    for _ in range(3):
        await guest.do("POST", "/guest/pickup/orders", wish)
    await problem(await guest.ask("POST", "/guest/pickup/orders", wish), "too-many")
    await admin(f"update restaurants.outlet_settings set ways_to_pay = '{{cash}}' where outlet_id = '{guests.outlet}'")
    assert (await guest.get("/guest/restaurant"))["payOnline"] is False
    await problem(await guest.ask("POST", "/guest/pickup/drafts", wish | {"mobile": "9800000001"}))


async def test_guests_are_shown_the_way_to_google(guests, place):
    office, phone = place.restaurant.office, await guests.sit()
    assert (await phone.get("/guest/restaurant"))["googleLink"] is None
    settings = (await office.get("/office/settings/outlet"))["settings"]
    link = "https://g.page/r/tadka-house/review"
    await office.do("PUT", "/office/settings/outlet", settings | {"googleLink": link})
    assert (await phone.get("/guest/restaurant"))["googleLink"] == link


async def test_the_browser_cannot_say_that_it_paid(guests):
    guest = guests.browser("guest")
    number = await guest.do("POST", "/guest/pickup/drafts", await guests.wish(guest, "Dal"))
    request = await guest.do("POST", f"/guest/pickup/drafts/{number}/payment-requests")
    forged = {"payment": "pay_x", "signature": "0" * 64}
    answer = await guest.ask("POST", f"/guest/pickup/payment-requests/{request['id']}/checkout", forged)
    assert answer.status_code == 400
    assert (await guest.get(f"/guest/pickup/payment-requests/{request['id']}"))["status"] == "waiting"


async def test_a_refund_that_the_company_refuses_is_reported(guests, database, monkeypatch):
    async def refuse(*_):
        raise gateway.RefusedByCompany("status 400")

    monkeypatch.setattr(gateway, "refund", refuse)
    number, _ = await guests.pay(guests.browser("guest"), "Dal")
    await guests.answer(number, "reject")
    async with database.transaction() as tx:
        restaurant = await tx.value("select restaurants.enter_by_outlet(:id)", id=uuid.UUID(guests.outlet))
        assert restaurant and await tx.value("select count(*) from core.checks where kind = 'refund-failed'") == 1


async def _refunds(guests):
    async with guests.place.restaurant.office.http._transport.app.state.database.transaction() as tx:
        await tx.value("select restaurants.enter_by_outlet(:id)", id=uuid.UUID(guests.outlet))
        rows = await tx.all("select serial, state, amount from payments.refunds order by serial")
    return [(refunds.number(row.serial), row.state, row.amount) for row in rows]


# ---------- two restaurants
async def test_a_till_answers_only_its_own_orders(guests, place, other_restaurant):
    guest = await guests.sit()
    number = await guests.order(guest, "Dal")
    await guest.do("POST", "/guest/visit/waiter-call", {"need": "water"})
    [call] = await place.till.get("/waiter-calls")
    cashier = await other_restaurant.add_person("Cashier", "1234")
    till = await other_restaurant.pair()
    await till.sign_in(cashier, "1234")
    assert (await till.get("/orders/incoming"))["orders"] == [] and await till.get("/waiter-calls") == []
    for method, path, body in (
        ("GET", f"/orders/{number}/pickup-times", None),
        ("POST", f"/orders/{number}/accept", {"readyAt": None}),
        ("POST", f"/orders/{number}/reject", {"reason": "x"}),
        ("POST", f"/waiter-calls/{call['id']}/done", None),
    ):
        assert (await till.ask(method, path, body)).status_code == 404, path
    assert (await place.kitchen.ask("POST", f"/orders/{number}/accept", {"readyAt": None})).status_code == 403, "a chef"
    assert len((await place.till.get("/orders/incoming"))["orders"]) == 1


async def test_a_guest_hears_news_only_while_the_visit_lasts(guests, database, admin, monkeypatch):
    guest = await guests.sit()
    ticket = await live.use_ticket((await guest.do("POST", "/live/ticket"))["ticket"])
    assert ticket.is_guest and str(ticket.visit) == guest.http.headers["X-Kosh-Visit"]
    monkeypatch.setattr(live_api, "CHECKS_ACCESS_EVERY", 0.01)
    ends = asyncio.create_task(live_api._until_no_access(database, ticket))
    await asyncio.sleep(0.3)
    assert not ends.done()
    await admin("update floor.table_visits set ends_at = now()")
    await asyncio.wait_for(ends, 5)


async def test_guests_never_reach_another_restaurant(guests, other_restaurant):
    guest = await guests.sit()
    await guests.order(guest, "Dal")
    office = other_restaurant.office
    await office.do("PUT", "/setup/areas", [{"id": str(uuid.uuid4()), "name": "Hall", "letter": "T", "tables": 2}])
    theirs = await office.do("POST", "/tables/qr-codes", {"makeNew": False})
    other = guests.browser("guest")
    found = await other.do("POST", "/guest/scan", {"code": theirs[0]["link"].split("/t/")[1]})
    other.http.headers["X-Kosh-Visit"] = found["visit"]
    seen = await other.get("/guest/visit")
    assert (seen["waiting"], seen["bills"]) == ([], [])
    assert (await other.get("/guest/menu"))["dishes"] == []
    # Someone else's visit is of no use without its key.
    other.http.headers["X-Kosh-Visit"] = guest.http.headers["X-Kosh-Visit"]
    await problem(await other.ask("GET", "/guest/visit"), "visit-over")
    for path in ("/orders/incoming", "/bills?state=open", "/setup"):
        assert (await guest.ask("GET", path)).status_code in (400, 401)


async def test_every_outlet_has_a_pickup_page_of_its_own(guests, place, browser, admin_rows, monkeypatch):
    office = place.restaurant.office
    settings = (await office.get("/office/settings/outlet"))["settings"]
    await office.do("PUT", "/office/settings/outlet", settings | {"name": "Fort Kochi"})
    address, _, page = (await office.get("/office/settings/outlet"))["pickupPage"].partition("/guest/#/r/")
    assert address == "http://kosh.test"
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", page)
    # Without a setting for the server, and next to another restaurant.
    monkeypatch.setattr(get_settings(), "pickup_outlet", uuid.uuid4())
    phone = browser("guest")
    await problem(await phone.ask("GET", "/guest/restaurant"), "no-pickup")
    here = {"X-Kosh-Page": page}
    assert (await phone.ask("GET", "/guest/restaurant", **here)).json()["outlet"] == "Fort Kochi"
    for wrong in ("nobody", "x'; drop table", page.upper()):
        await problem(await phone.ask("GET", "/guest/restaurant", **{"X-Kosh-Page": wrong}), "no-pickup")

    # A page keeps its name when the outlet gets another one, and a second outlet gets its own.
    await office.do("PUT", "/office/settings/outlet", settings | {"name": "Moved Away"})
    assert (await office.get("/office/settings/outlet"))["pickupPage"].endswith(f"/{page}")
    second = str(uuid.uuid4())
    await office.do("POST", "/office/outlets", {"id": second, "name": "Beach Road!"})
    [name] = await admin_rows(f"select page from restaurants.outlets where id = '{second}'")
    assert name.page.endswith("-beach-road")
    third = str(uuid.uuid4())
    await office.do("POST", "/office/outlets", {"id": third, "name": "Beach-Road"})
    [other] = await admin_rows(f"select page from restaurants.outlets where id = '{third}'")
    assert other.page == f"{name.page}-2"
