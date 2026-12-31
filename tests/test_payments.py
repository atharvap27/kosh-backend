"""Money through the payment company: it counts once, and only when their server says so."""

import hashlib
import hmac
import json
import uuid

import pytest
from pydantic import SecretStr

from kosh.counter import paying
from kosh.payments import gateway
from kosh.settings import get_settings
from tests.conftest import problem


async def ask_for(place, bill, amount):
    return await place.till.do("POST", "/payment-requests", {"bill": bill["id"], "mode": "upi", "amount": amount})


async def state(place, request):
    return (await place.till.get(f"/payment-requests/{request['id']}"))["status"]


async def test_the_guest_pays_on_the_test_page(place, browser):
    bill = await place.start("Dal")
    request = await ask_for(place, bill, 21000)
    assert request["upiLink"].startswith("/api/pay/") and not request["isByHand"]
    path = request["upiLink"].removeprefix("/api")
    guest = browser("guest")
    page = await guest.ask("GET", path)
    assert (
        "This is a test" in page.text and "₹210.00" in page.text and "nonce-" in page.headers["Content-Security-Policy"]
    )
    assert await state(place, request) == "waiting"
    assert (await guest.ask("POST", f"{path}/declined")).json() == {"status": "declined"}
    assert (await guest.ask("POST", f"{path}/received")).json() == {"status": "received"}
    done = await place.till.get(f"/bills/{bill['id']}")
    assert done["paidAt"] and [(each["mode"], each["amount"]) for each in done["payments"]] == [("upi", 21000)]
    # The till's screen says it too, and the page is opened again.
    await place.pay(bill, 21000, "upi", request)
    await guest.ask("POST", f"{path}/received")
    assert len((await place.till.get(f"/bills/{bill['id']}"))["payments"]) == 1


async def test_equal_parts_are_never_taken_for_each_other(place, browser):
    """The first guest's money reaches the server before the till knows it. The second guest pays the same amount."""
    bill = await place.start("Dal", "Dal")
    first = await ask_for(place, bill, 14000)
    await browser("guest").ask("POST", first["upiLink"].removeprefix("/api") + "/received")
    second = await ask_for(place, bill, 14000)
    for _ in range(2):
        after = await place.pay(bill, 14000, "upi", second, reference="412345678901")
        assert [each["amount"] for each in after["payments"]] == [14000, 14000]
    await problem(
        await place.till.ask(
            "POST", f"/bills/{bill['id']}/payments", {"mode": "upi", "amount": 100, "request": first["id"]}
        )
    )
    # The bank confirms the second guest a little later.
    await browser("guest").ask("POST", second["upiLink"].removeprefix("/api") + "/received")
    assert len((await place.till.get(f"/bills/{bill['id']}"))["payments"]) == 2


async def test_marked_by_hand_and_then_confirmed_is_one_payment(place, browser):
    bill = await place.start("Dal")
    request = await ask_for(place, bill, 21000)
    await place.pay(bill, 21000, "upi", reference="412345678901")
    await browser("guest").ask("POST", request["upiLink"].removeprefix("/api") + "/received")
    assert len((await place.till.get(f"/bills/{bill['id']}"))["payments"]) == 1


async def test_late_money_for_a_paid_bill_needs_checking(place, browser, database, restaurant):
    bill = await place.start("Dal")
    request = await ask_for(place, bill, 21000)
    await place.pay(bill, 21000)
    await browser("guest").ask("POST", request["upiLink"].removeprefix("/api") + "/received")
    async with database.transaction() as tx:
        mine = await tx.value("select restaurant_id from identity.owner_of(:mobile)", mobile=restaurant.mobile)
    async with database.transaction(mine) as tx:
        assert await tx.value("select count(*) from core.checks where kind = 'extra-payment'") == 1


@pytest.fixture
def webhook(monkeypatch, browser):
    monkeypatch.setattr(get_settings(), "razorpay_webhook_secret", SecretStr("only-for-tests"))
    http = browser("guest").http

    async def tell(order, event="evt_1", secret=b"only-for-tests"):
        news = {"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_1", "order_id": order}}}}
        body = json.dumps(news).encode()
        headers = {
            "X-Razorpay-Signature": hmac.new(secret, body, hashlib.sha256).hexdigest(),
            "X-Razorpay-Event-Id": event,
        }
        return await http.post("/webhooks/razorpay", content=body, headers=headers)

    return tell


async def test_a_webhook_is_only_a_reason_to_ask(place, webhook):
    bill = await place.start("Dal")
    request = await ask_for(place, bill, 21000)
    order, event = f"sim_{uuid.UUID(request['id']).hex}", uuid.uuid4().hex
    assert (await webhook(order, event, b"somebody else")).status_code == 400
    # Signed well, but the payment company itself knows of no money.
    assert (await webhook(order, event)).status_code == 204
    assert (await place.till.get(f"/bills/{bill['id']}"))["payments"] == []
    gateway.simulate(order, "received")
    for each in (event, uuid.uuid4().hex, uuid.uuid4().hex):
        assert (await webhook(order, each)).status_code == 204
    assert len((await place.till.get(f"/bills/{bill['id']}"))["payments"]) == 1
    assert (await webhook("order_unknown", uuid.uuid4().hex)).status_code == 204


async def test_the_clock_finds_money_that_nobody_told_us_about(place, database, admin):
    bill = await place.start("Dal")
    request = await ask_for(place, bill, 21000)
    gateway.simulate(f"sim_{uuid.UUID(request['id']).hex}", "received")
    await admin(
        f"update payments.payment_requests set created_at = now() - interval '1 minute' where id = '{request['id']}'"
    )
    await paying.look_at_waiting(database)
    assert (await place.till.get(f"/bills/{bill['id']}"))["paidAt"]


async def test_cash_works_when_razorpay_does_not_answer(place, monkeypatch):
    async def broken(*_):
        raise gateway.NotReachable

    bill = await place.start("Dal")
    request = await ask_for(place, bill, 21000)
    monkeypatch.setattr(gateway, "look", broken)
    assert await state(place, request) == "waiting"
    assert (await place.pay(bill, 21000))["paidAt"]


async def test_only_the_right_order_and_amount_count(monkeypatch):
    payment = {"id": "pay_1", "order_id": "order_1", "amount": 21000, "status": "captured"}

    async def answer(*_):
        return {"items": [payment]}

    monkeypatch.setattr(gateway, "_call", answer)
    account = gateway.Account("razorpay")
    assert (await gateway.look(account, "order_1", 21000)).state == "received"
    assert (await gateway.look(account, "order_1", 20999)).state == "waiting"
    assert (await gateway.look(account, "order_2", 21000)).state == "waiting"
    payment["status"] = "failed"
    assert (await gateway.look(account, "order_1", 21000)).state == "declined"


async def test_dues(place):
    person = await place.till.do("POST", "/till/customers", {"mobile": "9822000199", "name": "Rohan Mehta"})
    bill = await place.start("Dal")
    await place.till.do("PUT", f"/bills/{bill['id']}/customer", {"customer": person["id"], "company": None})
    assert (await place.pay(bill, 21000, "later"))["paidAt"]
    dues = await place.till.get(f"/till/customers/{person['id']}/dues")
    assert [(due["billNumber"], due["amount"]) for due in dues] == [("A1", 21000)]
    await place.till.do(
        "POST", f"/till/customers/{person['id']}/dues/payments", {"mode": "cash", "amount": 10000, "proof": {}}
    )
    assert [due["amount"] for due in await place.till.get(f"/till/customers/{person['id']}/dues")] == [11000]
    answer = await place.till.ask(
        "POST", f"/till/customers/{person['id']}/dues/payments", {"mode": "cash", "amount": 99000, "proof": {}}
    )
    await problem(answer)
