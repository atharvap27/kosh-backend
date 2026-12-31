"""Each restaurant's own Razorpay account: checked, encrypted, and used for nobody else's money."""

import hashlib
import hmac
import uuid

import pytest
from pydantic import SecretStr

from kosh.core.secrets import seal, unseal
from kosh.payments import gateway, refunds
from kosh.settings import get_settings
from tests.conftest import problem
from tests.test_guests import guests  # noqa: F401
from tests.test_payments import ask_for, state
from tests.test_walls import _restaurant_id

ASHA = {"keyId": "rzp_test_AshaAsha", "secret": "secret-of-asha"}
NEW = {"keyId": "rzp_test_AshaSecond", "secret": "second-secret-of-asha"}
SERVER = {"keyId": "rzp_test_Server", "secret": "secret-of-the-server"}


class Razorpay:
    """Their server. Each account has its keys, and knows only its own orders."""

    def __init__(self):
        self.keys = {each["keyId"]: each["secret"] for each in (ASHA, SERVER)}
        self.orders, self.paid, self.refunds, self.is_there = {}, {}, [], True

    async def call(self, account, method, path, content=None, headers=None):
        if not self.is_there:
            raise gateway.NotReachable
        if self.keys.get(account.key_id) != account.secret:
            raise gateway.WrongKeys("status 401")
        if path == "/orders":
            order = f"order_{uuid.uuid4().hex}"
            self.orders[order] = (account.key_id, content["amount"])
            return {"id": order}
        if path.startswith("/orders/"):
            order = path.split("/")[2]
            return {"items": [self.paid[order]] if order in self.paid else []}
        if path.endswith("/refund"):
            self.refunds.append((account.key_id, content["amount"]))
            theirs = {"id": "rfnd_1", "payment_id": path.split("/")[2], "status": "processed"}
            return theirs | {"amount": content["amount"]}
        return {"items": []}

    def pay(self, order):
        amount = self.orders[order][1]
        self.paid[order] = {"id": f"pay_{order}", "order_id": order, "amount": amount, "status": "captured"}


@pytest.fixture
def razorpay(monkeypatch):
    there = Razorpay()
    monkeypatch.setattr(gateway, "_call", there.call)
    monkeypatch.setattr(get_settings(), "simulated_payments", False)
    return there


async def page(place):
    return await place.restaurant.office.get("/office/settings/payments")


async def test_guests_pay_the_upi_id_until_an_account_is_connected(place, browser, razorpay):
    office = place.restaurant.office
    bill = await place.start("Dal")
    request = await ask_for(place, bill, 21000)
    assert request["isByHand"] and request["upiLink"].startswith("upi://pay?pa=test@upi&")
    before = await page(place)
    assert (before["online"], before["razorpay"]) == ("none", None)
    on = before["settings"] | {"on": before["settings"]["on"] | {"online": True}}
    refusal = await problem(await office.ask("PUT", "/office/settings/payments", on))
    assert refusal["detail"].startswith("Connect your Razorpay account first")

    refusal = await problem(await office.ask("PUT", "/office/razorpay", ASHA | {"secret": "not her secret"}))
    assert "does not know these two keys" in refusal["detail"]
    razorpay.is_there = False
    await problem(await office.ask("PUT", "/office/razorpay", ASHA), "no-gateway")
    razorpay.is_there = True
    assert (await page(place))["razorpay"] is None
    await office.do("PUT", "/office/razorpay", ASHA)
    after = await page(place)
    assert (after["online"], after["isTest"], after["razorpay"]["keyId"]) == ("razorpay", True, ASHA["keyId"])
    await office.do("PUT", "/office/settings/payments", on)

    request = await ask_for(place, bill, 21000)
    assert not request["isByHand"] and list(razorpay.orders.values()) == [(ASHA["keyId"], 21000)]
    guest = browser("guest")
    text = (await guest.ask("GET", request["upiLink"].removeprefix("/api"))).text
    assert ASHA["keyId"] in text and "This is a test" in text and ASHA["secret"] not in text
    assert await state(place, request) == "waiting"
    razorpay.pay(*razorpay.orders)
    assert (await guest.ask("POST", request["upiLink"].removeprefix("/api") + "/check")).json() == {
        "status": "received"
    }
    assert (await place.till.get(f"/bills/{bill['id']}"))["paidAt"]


async def test_the_secret_is_encrypted_and_never_shown(place, database, razorpay):
    office = place.restaurant.office
    await office.do("PUT", "/office/razorpay", ASHA)
    shown = [await office.ask("GET", path) for path in ("/office/settings/payments", "/setup", "/office/activity")]
    assert not [each for each in shown if ASHA["secret"] in each.text]
    async with database.transaction(await _restaurant_id(database, place.restaurant)) as tx:
        for table in ("payments.payment_accounts", "core.commands", "core.audit_log", "core.jobs"):
            rows = await tx.all(f"select to_jsonb(t)::text as row from {table} t")
            assert rows or table == "core.jobs"
            assert not [row for row in rows if ASHA["secret"] in row.row or ASHA["secret"].encode().hex() in row.row], (
                table
            )
    assert (await office.get("/office/activity"))["lines"][0]["what"] == "Connected a Razorpay account for tests"


def test_what_is_sealed_opens_only_where_it_belongs(monkeypatch):
    sealed = seal("secret", "razorpay", "a", "1")
    assert sealed != seal("secret", "razorpay", "a", "1")
    assert unseal(sealed, "razorpay", "a", "1") == "secret"
    assert unseal(sealed, "razorpay", "b", "1") is None and unseal(sealed, "razorpay", "a1", "") is None
    monkeypatch.setattr(get_settings(), "secret_key", SecretStr("another"))
    assert unseal(sealed, "razorpay", "a", "1") is None


async def test_live_keys_only_for_real_customers(place, browser, razorpay, monkeypatch):
    office, live = place.restaurant.office, {"keyId": "rzp_live_AshaLive", "secret": "live-secret-of-asha"}
    razorpay.keys[live["keyId"]] = live["secret"]
    refusal = await problem(await office.ask("PUT", "/office/razorpay", live))
    assert "only for trying out" in refusal["detail"]
    for wrong in ({"keyId": "asha"}, {"secret": ""}, {"keyId": "rzp_test_x'<script>"}):
        await problem(await office.ask("PUT", "/office/razorpay", ASHA | wrong), "wrong-input")
    # The owner of this server allows it before there are other real customers.
    monkeypatch.setattr(get_settings(), "live_payments", True)
    await office.do("PUT", "/office/razorpay", live)
    assert (await page(place))["isTest"] is False
    request = await ask_for(place, await place.start("Dal"), 21000)
    text = (await browser("guest").ask("GET", request["upiLink"].removeprefix("/api"))).text
    assert "Pay with Razorpay<" in text
    assert not [word for word in ("This is a test", "(test)", "Test payment") if word in text]


async def test_whoever_guesses_keys_is_stopped(place, razorpay):
    office = place.restaurant.office
    answers = [
        await office.ask("PUT", "/office/razorpay", ASHA | {"secret": f"wrong secret {each}"}) for each in range(11)
    ]
    assert [answer.json()["code"] for answer in answers] == ["refused"] * 10 + ["too-many"]


async def test_money_goes_back_through_the_account_it_came_to(guests, database, razorpay):  # noqa: F811
    office = guests.place.restaurant.office
    await office.do("PUT", "/office/razorpay", ASHA)
    phone = guests.browser("guest")
    numbers = []
    for name in ("Dal", "Naan"):
        number = await phone.do("POST", "/guest/pickup/drafts", await guests.wish(phone, name))
        asked = await phone.do("POST", f"/guest/pickup/drafts/{number}/payment-requests")
        assert asked["checkout"]["key"] == ASHA["keyId"]
        order = asked["checkout"]["orderId"]
        razorpay.pay(order)
        path = f"/guest/pickup/payment-requests/{asked['id']}/checkout"
        forged, right = (
            hmac.new(secret.encode(), f"{order}|pay_{order}".encode(), hashlib.sha256).hexdigest()
            for secret in (SERVER["secret"], ASHA["secret"])
        )
        assert (await phone.ask("POST", path, {"payment": f"pay_{order}", "signature": forged})).status_code == 400
        assert await phone.do("POST", path, {"payment": f"pay_{order}", "signature": right}) == {"status": "received"}
        numbers.append(number)

    razorpay.keys[NEW["keyId"]] = NEW["secret"]
    await office.do("PUT", "/office/razorpay", NEW)
    await guests.answer(numbers[0], "reject")
    assert [each[0] for each in razorpay.refunds] == [ASHA["keyId"]]
    # The owner made new keys for the same account, so the old ones stopped working there.
    del razorpay.keys[ASHA["keyId"]]
    await guests.answer(numbers[1], "reject")
    assert [each[0] for each in razorpay.refunds] == [ASHA["keyId"], NEW["keyId"]]

    await office.do("DELETE", "/office/razorpay")
    assert (await page(guests.place))["razorpay"] is None
    assert (await phone.get("/guest/restaurant"))["payOnline"] is False
    async with database.transaction(await _restaurant_id(database, guests.place.restaurant)) as tx:
        assert await tx.value("select count(*) from payments.payment_accounts where sealed_secret is not null") == 0


async def test_a_refund_without_an_account_is_for_a_person(guests, database, razorpay):  # noqa: F811
    office, phone = guests.place.restaurant.office, guests.browser("guest")
    await office.do("PUT", "/office/razorpay", ASHA)
    number = await phone.do("POST", "/guest/pickup/drafts", await guests.wish(phone, "Dal"))
    asked = await phone.do("POST", f"/guest/pickup/drafts/{number}/payment-requests")
    razorpay.pay(asked["checkout"]["orderId"])
    assert (await phone.get(f"/guest/pickup/payment-requests/{asked['id']}"))["status"] == "received"
    await office.do("DELETE", "/office/razorpay")
    await guests.answer(number, "reject")
    async with database.transaction(await _restaurant_id(database, guests.place.restaurant)) as tx:
        assert await tx.value("select count(*) from core.checks where kind = 'refund-failed'") == 1
    await refunds.look_at_open(database)
    assert razorpay.refunds == []


async def test_the_keys_of_the_server_are_only_for_the_demo_restaurant(place, other_restaurant, razorpay, monkeypatch):
    """Otherwise the guests of everyone would pay into one account."""
    monkeypatch.setattr(get_settings(), "razorpay_key_id", SERVER["keyId"])
    monkeypatch.setattr(get_settings(), "razorpay_key_secret", SecretStr(SERVER["secret"]))
    assert (await page(place))["online"] == "none"
    outlet = (await place.restaurant.office.get("/office/outlets"))["current"]["id"]
    monkeypatch.setattr(get_settings(), "pickup_outlet", uuid.UUID(outlet))
    shown = await page(place)
    assert (shown["online"], shown["razorpay"]) == ("razorpay", None)
    assert (await other_restaurant.office.get("/office/settings/payments"))["online"] == "none"
    await ask_for(place, await place.start("Dal"), 21000)
    assert [key for key, _ in razorpay.orders.values()] == [SERVER["keyId"]]
    # The own account comes first.
    await place.restaurant.office.do("PUT", "/office/razorpay", ASHA)
    await ask_for(place, await place.start("Dal"), 21000)
    assert [key for key, _ in razorpay.orders.values()] == [SERVER["keyId"], ASHA["keyId"]]
    await problem(await place.till.ask("PUT", "/office/razorpay", ASHA), "signed-out")
