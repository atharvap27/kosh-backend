"""Tips: the guest chooses, the captain gets all of it with the pay, and the bill, its GST and the sales stay as they are."""

import pytest

from kosh.core.context import Context
from kosh.staff import pay as staff_pay
from tests.conftest import problem
from tests.offline_till import OfflineTill
from tests.test_guests import guests  # noqa: F401
from tests.test_sales import TODAY
from tests.test_staff import LAST_MONTH, month, team  # noqa: F401
from tests.test_walls import _restaurant_id

# Two dal and a naan: ₹450 and GST.
BILL, TIP = 47300, 4500


async def table_bill(place, table="T1"):
    """With Pooja as its captain."""
    bill = await place.seat(table, "Dal", "Dal", "Naan")
    await place.phone.do("POST", f"/bills/{bill['id']}/kots", {})
    return bill


async def pay(place, bill, amount=BILL, tip=TIP, mode="cash", request=None, **proof):
    body = {"mode": mode, "amount": amount, "tip": tip, "proof": proof, "request": request and request["id"]}
    return await place.till.ask("POST", f"/bills/{bill['id']}/payments", body)


async def ask_for(place, bill, amount=BILL, tip=TIP):
    body = {"bill": bill["id"], "mode": "upi", "amount": amount, "tip": tip}
    return await place.till.do("POST", "/payment-requests", body)


async def void(place, bill):
    office = place.restaurant.office
    await office.do("PUT", "/office/pin", {"pin": "4321"})
    body = {"reason": "Made twice", "pin": "4321"}
    assert await office.do("POST", f"/office/sales/{bill['id']}/void", body) == {"status": "ok"}


async def tips_of(crew, person, of=TODAY):
    line = (await crew.lines(of)).get(person)
    return line and (line["tips"], line["tipBills"])


async def test_a_tip_goes_from_the_guests_phone_to_the_payslip(team, guests, place):  # noqa: F811
    bill = await table_bill(place)
    phone = await guests.sit()
    refused = await phone.ask("POST", "/guest/visit/bill-request", {"payBy": "cash", "tip": BILL + 100})
    assert "more than the bill" in (await problem(refused, "tip"))["detail"]
    # Whole rupees only.
    assert (await phone.ask("POST", "/guest/visit/bill-request", {"payBy": "cash", "tip": 4550})).status_code == 422
    assert await phone.do("POST", "/guest/visit/bill-request", {"payBy": "cash", "tip": TIP})
    asked = (await place.till.get(f"/bills/{bill['id']}"))["asked"]
    assert (asked["payBy"], asked["tip"], asked["by"]) == ("cash", TIP, None)

    paid = (await pay(place, bill)).json()
    assert paid["paidAt"] and [(each["amount"], each["tip"]) for each in paid["payments"]] == [(BILL, TIP)]
    seen = (await phone.get("/guest/visit"))["paid"]
    assert sum(each["amount"] + each["tip"] for each in seen["payments"]) == BILL + TIP
    # Pooja looked after the table, and Sunita took the money.
    assert (await tips_of(team, team.pooja), await tips_of(team, team.sunita)) == ((TIP, 1), (0, 0))

    day = (await place.till.get("/day"))["open"]
    assert (day["sales"], day["tips"]) == (BILL, {"cash": TIP})
    cash = day["cash"]
    assert (cash["received"], cash["tips"], cash["elsewhere"], cash["givenBack"]) == (BILL, TIP, 0, 0)
    assert cash["expected"] == cash["opening"] + BILL + TIP

    # The drawer holds the tip too, and the owner reads it in the report of the day.
    allowed = await place.agree("close-day")
    assert (await place.till.ask("POST", "/day/allow", **allowed)).is_success
    await place.till.do("PUT", "/day/cash-count", {"value": 1, "pieces": cash["expected"] // 100})
    report = await place.till.do("POST", "/day/close")
    assert (report["total"], report["tips"], report["cashDifference"]) == (BILL, {"cash": TIP}, 0)
    in_office = await place.restaurant.office.get(f"/office/reports/z/{TODAY}")
    assert (in_office["total"], in_office["tips"]) == (BILL, {"cash": TIP})


async def test_nobody_types_a_zero_too_many(place):
    bill = await table_bill(place)
    assert "more than the bill" in (await problem(await pay(place, bill, tip=BILL + 100)))["detail"]
    await problem(await pay(place, bill, tip=TIP, mode="later"))
    body = {"bill": bill["id"], "mode": "upi", "amount": BILL, "tip": BILL + 100}
    await problem(await place.till.ask("POST", "/payment-requests", body))
    assert (await place.till.get(f"/bills/{bill['id']}"))["payments"] == []


async def test_razorpay_gets_both_in_one_go(team, place, browser):  # noqa: F811
    bill = await table_bill(place)
    request = await ask_for(place, bill)
    path = request["upiLink"].removeprefix("/api")
    page = (await browser("guest").ask("GET", path)).text
    assert "₹518.00" in page and "With a tip of ₹45" in page
    await browser("guest").ask("POST", path + "/received")
    # The till's screen says it too.
    assert (await pay(place, bill, mode="upi", request=request)).is_success
    done = await place.till.get(f"/bills/{bill['id']}")
    assert done["paidAt"] and [(each["amount"], each["tip"]) for each in done["payments"]] == [(BILL, TIP)]
    assert await tips_of(team, team.pooja) == (TIP, 1)
    [upi] = [mode for mode in (await place.till.get("/day"))["open"]["modes"] if mode["mode"] == "upi"]
    assert upi["amount"] == BILL


async def test_a_bill_that_is_paid_twice_gives_one_tip(team, place, browser):  # noqa: F811
    """Someone took cash while the guest was paying by UPI. All of the second payment goes back."""
    bill = await table_bill(place)
    request = await ask_for(place, bill)
    assert (await pay(place, bill)).is_success
    await browser("guest").ask("POST", request["upiLink"].removeprefix("/api") + "/received")
    assert await tips_of(team, team.pooja) == (TIP, 1)
    [second] = await team.run("select amount, extra, tip from payments.payments where method = 'upi'")
    assert (second.amount, second.extra, second.tip) == (BILL + TIP, BILL + TIP, 0)


async def test_each_guest_of_a_shared_bill_may_tip(team, place):  # noqa: F811
    bill = await table_bill(place)
    assert (await pay(place, bill, 20000, 2000)).is_success
    after = (await pay(place, bill, 27300, 1000, "card", cardLast4="1234", approvalCode="A1")).json()
    assert after["paidAt"] and [each["tip"] for each in after["payments"]] == [2000, 1000]
    assert await tips_of(team, team.pooja) == (3000, 1)


async def test_without_a_captain_it_goes_to_whoever_took_the_money(team, place):  # noqa: F811
    bill = await place.start("Dal")
    assert (await pay(place, bill, 21000, 2000)).is_success
    assert await tips_of(team, team.sunita) == (2000, 1)


async def test_a_void_bill_takes_its_tip_along(team, place):  # noqa: F811
    bill = await table_bill(place)
    await pay(place, bill)
    await void(place, bill)
    assert await tips_of(team, team.pooja) == (0, 0)
    day = (await place.till.get("/day"))["open"]
    assert (day["sales"], day["tips"]) == (0, {})
    # The drawer has what it had in the morning.
    assert day["cash"]["expected"] == day["cash"]["opening"]


async def test_a_refund_leaves_the_tip(team, place):  # noqa: F811
    bill = await table_bill(place)
    await pay(place, bill)
    body = {"lines": None, "amount": BILL, "reason": "Cold food"}
    office = place.restaurant.office
    await office.do("POST", f"/office/sales/{bill['id']}/refund", body)
    assert await tips_of(team, team.pooja) == (TIP, 1)
    assert sum(row.amount for row in await team.run("select amount from payments.refunds")) == BILL


async def test_the_pay_has_the_tips_and_no_advance_comes_off_them(team, place):  # noqa: F811
    await team.everyone_has_pay()
    await team.set_pay(team.pooja, "Pooja Kale", "Captain", 1850000, mobile="9822000102")
    await pay(place, await table_bill(place))
    # As if she got another one last month.
    await team.run(
        "insert into staff.tips (id, restaurant_id, outlet_id, person_id, payment_id, amount, day)"
        " select gen_random_uuid(), restaurant_id, outlet_id, person_id, payment_id, 246000, :day from staff.tips",
        day=LAST_MONTH,
    )
    line = (await team.lines())[team.pooja]
    assert (line["tips"], line["tipBills"], line["toPay"]) == (246000, 1, line["base"] + 246000)
    assert (await team.approve()).is_success
    kept = (await team.lines())[team.pooja]
    assert (kept["tips"], kept["tipBills"], kept["toPay"]) == (246000, 1, line["toPay"])
    await team.office.do("POST", f"/office/pay/{month(LAST_MONTH)}/payslips/{team.pooja}/send", {})
    [message, *_] = await team.run("select text from messaging.messages where kind = 'payslip' and text like '%tips%'")
    assert "₹2,460 in tips from guests" in message.text
    assert await tips_of(team, team.pooja) == (TIP, 1)


async def test_a_tip_from_a_till_that_was_offline_until_the_month_was_approved(team, place, database):  # noqa: F811
    """It comes with the next pay, because the old payslip does not change any more."""
    await team.everyone_has_pay()
    assert (await team.approve()).is_success
    bill = await table_bill(place)
    await pay(place, bill)
    [row] = await team.run("select payment_id, outlet_id, person_id from staff.tips")
    restaurant = await _restaurant_id(database, place.restaurant)
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant)
        context.outlet = row.outlet_id
        await staff_pay.add_tip(context, row.person_id, row.payment_id, 1000, LAST_MONTH)
    assert (await tips_of(team, team.pooja, LAST_MONTH), await tips_of(team, team.pooja)) == ((0, 0), (TIP + 1000, 1))


async def test_an_offline_till_takes_a_tip(team, place):  # noqa: F811
    till = await OfflineTill.of(place)
    bill = till.start("Dal")
    till.pay(bill, tip=1000)
    assert not (await till.send())["setAside"]
    paid = await place.till.get(f"/bills/{bill['id']}")
    assert [(each["amount"], each["tip"]) for each in paid["payments"]] == [(21000, 1000)]
    assert await tips_of(team, team.sunita) == (1000, 1)


async def test_an_older_app_without_tips_still_works(place):
    bill = await place.start("Dal")
    await place.pay(bill, 21000)
    assert (await place.till.get(f"/bills/{bill['id']}"))["payments"][0]["tip"] == 0


@pytest.mark.parametrize("tip", [-100, 150, 1_000_001_00])
async def test_only_a_sensible_tip_fits(place, tip):
    bill = await place.start("Dal")
    assert (await pay(place, bill, 21000, tip)).status_code == 422
