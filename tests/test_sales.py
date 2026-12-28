"""Sales in the Back office: the list, refunds, voids, and what the figures say afterwards."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tests.conftest import problem

CALENDAR = datetime.now(ZoneInfo("Asia/Kolkata")).date()
# The day that a sale counts for: until 5 am it is still the evening before.
TODAY = (datetime.now(ZoneInfo("Asia/Kolkata")) - timedelta(hours=5)).date()
DAYS = f"from={TODAY}&to={TODAY}"
BOTH = f"{DAYS}&beforeFrom={TODAY - timedelta(days=1)}&beforeTo={TODAY - timedelta(days=1)}"


@pytest.fixture
async def office(place):
    return place.restaurant.office


async def sale_of(office, bill):
    return await office.get(f"/office/sales/{bill['id']}")


async def give_back(office, bill, dishes=None, amount=0, reason="Food complaint"):
    lines = None
    if dishes is not None:
        lines = [{"lineId": bill["lines"][line]["id"], "quantity": count} for line, count in dishes.items()]
    return await office.ask(
        "POST", f"/office/sales/{bill['id']}/refund", {"lines": lines, "amount": amount, "reason": reason}
    )


async def test_a_refund_after_a_complaint(place, office):
    """One naan of ₹50 plus GST comes back from a cash bill of ₹315: Dal, Naan, Naan."""
    bill = await place.start("Dal", "Naan", "Naan")
    await place.pay(bill, 31500)
    answer = await give_back(office, bill, {1: 1})
    assert answer.json() == 5300, answer.text
    sale = await sale_of(office, bill)
    assert (sale["status"], sale["total"], sale["refunded"]) == ("part-refund", 31500, 5300)
    change = sale["changes"][0]
    assert (change["what"], change["amount"], change["reason"], change["by"]) == (
        "refund",
        5300,
        "Food complaint",
        "Asha Rao",
    )
    assert change["money"] == [{"mode": "cash", "amount": 5300, "state": "done", "byHand": True}]
    assert sale["linesBack"] == [{"lineId": bill["lines"][1]["id"], "quantity": 1}]
    # The bill itself is as it was printed.
    assert sale["bill"]["lines"][1]["quantity"] == 2

    row = (await office.get(f"/office/sales?{DAYS}"))["sales"][0]
    assert (row["status"], row["total"], row["modes"]) == ("part-refund", 31500, ["cash"])
    day = (await place.till.get("/day"))["open"]
    assert (day["bills"], day["sales"]) == (1, 26200)
    cash = day["cash"]
    assert (cash["received"], cash["paidOut"]["amount"], cash["givenBack"]) == (31500, 5300, 5300)
    assert cash["expected"] == cash["opening"] + 26200

    # The other naan and the dal can still go back, but not this one again.
    refusal = await problem(await give_back(office, bill, {1: 2}))
    assert "given back already" in refusal["detail"]
    assert (await give_back(office, bill, amount=999999)).json() == 26200
    await problem(await give_back(office, bill, amount=100))
    assert (await sale_of(office, bill))["status"] == "refunded"


async def test_the_taxes_of_all_refunds_add_up_to_those_of_the_bill(place, office, database):
    bill = await place.start("Dal", "Naan", "Lassi")
    await place.pay(bill, 34700)
    for amount in (3333, 7777, 11111, 34700):
        assert (await give_back(office, bill, amount=amount)).is_success
    async with database.transaction() as tx:
        await tx.enter_restaurant(
            await tx.value("select restaurant_id from identity.owner_of(:mobile)", mobile=place.restaurant.mobile)
        )
        sold = await tx.one("select taxable, cgst, sgst, round_off, total from billing.bills")
        back = await tx.one(
            "select sum(taxable) as taxable, sum(cgst) as cgst, sum(sgst) as sgst, sum(round_off) as round_off,"
            " sum(total) as total from billing.credit_notes"
        )
        taxes = await tx.one("select sum(taxable) as taxable, sum(amount) as amount from billing.credit_note_taxes")
    assert tuple(back) == tuple(sold)
    assert (taxes.taxable, taxes.amount) == (sold.taxable * 2, sold.cgst + sold.sgst)


async def test_only_the_right_pin_voids_a_bill(place, office):
    bill = await place.start("Dal")
    await place.pay(bill, 21000)
    path = f"/office/sales/{bill['id']}/void"
    refusal = await problem(await office.ask("POST", path, {"reason": "Made twice", "pin": "4321"}))
    assert "Set your PIN first" in refusal["detail"]
    await office.do("PUT", "/office/pin", {"pin": "4321"})
    assert (await office.get("/office/settings/payments"))["hasPin"] is True
    assert await office.do("POST", path, {"reason": "Made twice", "pin": "1111"}) == {"status": "wrong", "triesLeft": 4}
    assert (await sale_of(office, bill))["status"] == "paid"
    assert await office.do("POST", path, {"reason": "Made twice", "pin": "4321"}) == {"status": "ok"}
    sale = await sale_of(office, bill)
    assert (sale["status"], sale["changes"][0]["what"]) == ("void", "void")
    day = (await place.till.get("/day"))["open"]
    assert (day["bills"], day["sales"], day["cash"]["expected"]) == (0, 0, day["cash"]["opening"])
    await problem(await office.ask("POST", path, {"reason": "Again", "pin": "4321"}))


async def test_a_refund_first_lowers_what_a_regular_owes(place, office):
    bill = await place.start("Dal")
    person = await place.till.do("POST", "/till/customers", {"mobile": "9822000155", "name": "Rohan"})
    await place.till.do("PUT", f"/bills/{bill['id']}/customer", {"customer": person["id"]})
    await place.pay(bill, 21000, "later")
    assert (await give_back(office, bill, amount=5000)).json() == 5000
    dues = await place.till.get(f"/till/customers/{person['id']}/dues")
    assert [due["amount"] for due in dues] == [16000]
    # Nobody took cash out of the drawer for it.
    assert (await place.till.get("/day"))["open"]["cash"]["paidOut"]["amount"] == 0


async def test_an_online_payment_goes_back_by_itself(place, office, browser):
    bill = await place.start("Dal")
    request = await place.till.do("POST", "/payment-requests", {"bill": bill["id"], "mode": "upi", "amount": 21000})
    await browser("guest").ask("POST", f"{request['upiLink'].removeprefix('/api')}/received")
    await place.till.get(f"/payment-requests/{request['id']}")
    await place.pay(bill, 21000, "upi", request)
    assert (await give_back(office, bill, amount=21000)).json() == 21000
    money = (await sale_of(office, bill))["changes"][0]["money"]
    assert [(each["mode"], each["amount"], each["byHand"]) for each in money] == [("upi", 21000, False)]
    assert money[0]["state"] in ("accepted", "done")


async def test_the_list_finds_and_filters(place, office):
    first, second = await place.start("Dal"), await place.start("Naan")
    person = await place.till.do("POST", "/till/customers", {"mobile": "9822000156", "name": "Meera Shah"})
    await place.till.do("PUT", f"/bills/{first['id']}/customer", {"customer": person["id"]})
    await place.pay(first, 21000)
    await place.pay(second, 5300, "upi", reference="412345678901")
    await give_back(office, second, amount=5300)

    async def numbers(**filters):
        found = filters.pop("find", "")
        words = "".join(f"&{name}={value}" for name, value in filters.items())
        answer = await office.ask("GET", f"/office/sales?{DAYS}{words}", **{"X-Kosh-Find": found})
        assert answer.is_success, answer.text
        return [row["id"] for row in answer.json()["sales"]]

    assert await numbers() == [second["id"], first["id"]]
    assert await numbers(mode="cash") == [first["id"]]
    assert await numbers(status="refund") == [second["id"]]
    assert await numbers(status="void") == []
    assert await numbers(kind="dine-in") == []
    assert await numbers(find="meera") == [first["id"]]
    assert await numbers(find="98220%2000156") == [first["id"]]
    assert await numbers(find=first["number"]) == [first["id"]]
    assert await numbers(staff="Sunita%20Pawar") == [second["id"], first["id"]]
    everything = await office.get(f"/office/sales?{DAYS}")
    assert (everything["bills"], everything["amount"], everything["more"]) == (2, 21000, 0)
    assert everything["staff"] == ["Sunita Pawar"]


async def test_the_dashboard_adds_up(place, office):
    assert await office.get(f"/office/dashboard?{BOTH}") is None
    bill = await place.start("Dal", "Naan", "Naan")
    await place.pay(bill, 31500)
    await place.seat("T1", "Lassi")
    await give_back(office, bill, {1: 1})
    page = await office.get(f"/office/dashboard?{BOTH}")
    assert page["now"] == {"sales": 26200, "bills": 1, "guests": page["now"]["guests"], "discounts": 0}
    assert page["before"]["sales"] == 0
    assert sum(hour["now"] for hour in page["hours"]) == 26200
    assert page["days"] == [{"day": str(TODAY), "sales": 26200}]
    assert {dish["name"]: dish["quantity"] for dish in page["dishes"]} == {"Dal": 1, "Naan": 2}
    assert page["modes"] == [{"mode": "cash", "bills": 1, "amount": 26200}]
    assert (page["busyTables"], page["shortTill"], page["checks"]) == (1, None, [])
    overview = await office.get(f"/office/outlets/overview?{BOTH}")
    assert [(each["now"]["sales"], each["weekSales"], each["open"]) for each in overview] == [(26200, 26200, True)]


async def test_what_needs_the_owner_is_asked_once(place, office, admin):
    """A guest paid twice. The owner gives it back."""
    bill = await place.start("Dal")
    request = await place.till.do("POST", "/payment-requests", {"bill": bill["id"], "mode": "upi", "amount": 21000})
    await place.pay(bill, 21000)
    # The money arrives although the bill was paid in cash.
    await browser_pays(place, request)
    page = await office.get(f"/office/dashboard?{BOTH}")
    assert [(check["kind"], check["amount"]) for check in page["checks"]] == [("extra-payment", 21000)]
    check = page["checks"][0]
    path = f"/office/checks/{check['id']}/answer"
    await problem(await office.ask("POST", path, {"answer": "gave-back"}))
    await office.do("POST", path, {"answer": "give-back"})
    assert (await office.get(f"/office/dashboard?{BOTH}"))["checks"] == []
    await problem(await office.ask("POST", path, {"answer": "give-back"}))


async def browser_pays(place, request):
    guest = place.restaurant.browser("guest")
    answer = await guest.ask("POST", f"{request['upiLink'].removeprefix('/api')}/received")
    assert answer.status_code < 400, answer.text
    await place.till.get(f"/payment-requests/{request['id']}")


async def test_exports_hold_every_bill_and_are_written_down(place, office, database):
    bill = await place.start("Dal", "Naan")
    await place.pay(bill, 26300)
    await give_back(office, bill, {1: 1})
    export = await office.get(f"/office/sales-export?{DAYS}")
    row = export["bills"][0]
    assert (row["taxable"], row["cgst"], row["sgst"], row["roundOff"], row["total"]) == (25000, 625, 625, 50, 26300)
    assert (row["rates"], row["dishes"]) == ([5], [["Dal", 1, 20000], ["Naan", 1, 5000]])
    assert [(note["bill"], note["amount"]) for note in export["notes"]] == [(row["number"], 5300)]
    assert export["days"][0]["total"] == 21000
    await problem(await office.ask("GET", f"/office/sales-export?from={TODAY - timedelta(days=40)}&to={TODAY}"))

    news = {"what": "Sales", "format": "pdf", "from": str(TODAY), "to": str(TODAY), "title": "Sales", "subtitle": "दाल"}
    sheets = [{"name": "Bills", "columns": ["Bill", ">Amount"], "rows": [["A1", "₹263"]] * 60}]
    answer = await office.ask("POST", "/office/exports", news | {"sheets": sheets})
    assert answer.content.startswith(b"%PDF"), answer.text
    assert (await office.ask("POST", "/office/exports", news | {"format": "excel"})).status_code == 204
    sheets[0]["rows"] = [["A1"]]
    await problem(await office.ask("POST", "/office/exports", news | {"sheets": sheets}))
    paper = await office.do("POST", f"/office/sales/{bill['id']}/print")
    file = await office.ask("GET", f"/office/prints/{paper['id']}/file")
    assert file.content.startswith(b"%PDF")
    assert await office.do("POST", f"/office/sales/{bill['id']}/send", {"mobile": "9822000157"}) is False
    refusal = await problem(
        await office.ask("POST", "/office/sales-export/send", {"from": str(TODAY), "to": str(TODAY)})
    )
    assert "accountant" in refusal["detail"]
