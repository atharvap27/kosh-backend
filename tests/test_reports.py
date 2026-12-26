"""The reports of the Back office, and the file for the GST portal."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from kosh.billing.gst import is_gstin
from tests.conftest import problem
from tests.test_sales import DAYS, TODAY, give_back

# GST goes by the date on the bill. After midnight that is a day later than the business day.
CALENDAR = datetime.now(ZoneInfo("Asia/Kolkata")).date()
TAX_DAYS = f"from={CALENDAR}&to={CALENDAR}"


@pytest.fixture
async def office(place):
    return place.restaurant.office


async def company_bill(place, *dishes, gstin):
    bill = await place.start(*dishes)
    person = await place.till.do("POST", "/till/customers", {"mobile": "9822000161", "name": "Anil"})
    company = {"gstin": gstin, "name": "Anil Traders", "address": "2 MG Road, Pune"}
    await place.till.do("PUT", f"/bills/{bill['id']}/customer", {"customer": person["id"], "company": company})
    return bill


def test_the_last_letter_of_a_gstin_is_checked():
    assert is_gstin("27AAPFU0939F1ZV") and is_gstin("06AAGCH6000C1Z9")
    assert not is_gstin("27AAPFU0939F1ZW") and not is_gstin("27AAPFU0939F1Z") and not is_gstin("")


async def test_what_the_gst_report_says(place, office):
    walk_in = await place.start("Dal", "Naan")
    await place.pay(walk_in, 26300)
    await give_back(office, walk_in, {1: 1})
    wrong = await company_bill(place, "Dal", gstin="27ABCDE1234F1Z5")
    await place.pay(wrong, 21000)
    right = await company_bill(place, "Naan", gstin="27AAPFU0939F1ZV")
    await place.pay(right, 5300)

    report = await office.get(f"/office/reports/gst?{TAX_DAYS}")
    outlet = report["outlets"][0]
    assert (outlet["bills"], outlet["rates"]) == (3, [5])
    assert outlet["taxable"] + outlet["cgst"] + outlet["sgst"] == pytest.approx(outlet["total"], abs=100)
    assert outlet["total"] == 26300 - 5300 + 21000 + 5300
    assert report["companies"] == {"bills": 2, "taxable": 25000}
    assert [code["code"] for code in report["codes"]] == ["996331"]
    assert report["creditNotes"]["bills"] == 1
    assert (report["voids"], report["wrongGstins"], report["missingNumbers"]) == (0, 1, 0)

    bills = await office.get(f"/office/reports/gst/wrong-gstins?{TAX_DAYS}")
    assert [bill["id"] for bill in bills] == [wrong["id"]]
    path = f"/office/reports/gst/bills/{wrong['id']}/gstin"
    await problem(await office.ask("PUT", path, {"gstin": "27ABCDE1234F1Z5"}))
    await office.do("PUT", path, {"gstin": "27ABCDE1234F1Z0"})
    assert await office.get(f"/office/reports/gst/wrong-gstins?{TAX_DAYS}") == []

    file = (await office.get(f"/office/reports/gst/file?{TAX_DAYS}"))[0]
    assert file["gstin"] is None
    content = file["content"]
    assert (content["gstin"], content["fp"]) == ("27ABCDE1234F1Z5", f"{CALENDAR:%m%Y}")
    assert {company["ctin"] for company in content["b2b"]} == {"27ABCDE1234F1Z0", "27AAPFU0939F1ZV"}
    # ₹200 of dal stay with the guest without a GSTIN. The naan came back.
    assert content["b2cs"][0]["txval"] == pytest.approx(200, abs=0.5)
    invoices = next(each for each in content["doc_issue"]["doc_det"] if each["doc_num"] == 1)
    assert sum(series["totnum"] for series in invoices["docs"]) == 3
    long_time = await office.ask("GET", f"/office/reports/gst/file?from={TODAY - timedelta(days=40)}&to={TODAY}")
    await problem(long_time)


async def test_what_sold_how_and_by_whom(place, office):
    seated = await place.seat("T1", "Dal", "Lassi")
    await place.pay(seated, 29400)
    bill = await place.start("Naan", "Naan")
    agreed = await place.agree("discount", bill["id"], 1000)
    off = {"discount": {"kind": "percent", "value": 10, "reason": "Food complaint"}}
    assert (await place.till.ask("PUT", f"/bills/{bill['id']}/discount", off, **agreed)).is_success
    await place.pay(bill, 9500, "upi", reference="412345678901")
    await give_back(office, seated, amount=1400)

    items = await office.get(f"/office/reports/items?{DAYS}")
    assert {item["name"]: item["quantity"] for item in items} == {"Dal": 1, "Lassi": 1, "Naan": 2}
    categories = await office.get(f"/office/reports/categories?{DAYS}")
    assert [each["name"] for each in categories] == ["Food"]
    modes = await office.get(f"/office/reports/payments?{DAYS}")
    assert {each["mode"]: (each["bills"], each["amount"]) for each in modes} == {"cash": (1, 28000), "upi": (1, 9500)}
    leaks = await office.get(f"/office/reports/leaks?{DAYS}")
    assert {(leak["what"], leak["amount"], leak["reason"]) for leak in leaks} == {
        ("refund", 1400, "Food complaint"),
        ("discount", 1000, "Food complaint"),
    }
    people = {each["name"]: each for each in await office.get(f"/office/reports/staff?{DAYS}")}
    assert (people["Pooja Kale"]["role"], people["Pooja Kale"]["bills"]) == ("Captain", 1)
    assert people["Pooja Kale"]["minutes"] == 0
    assert (people["Sunita Pawar"]["bills"], people["Sunita Pawar"]["discounts"]) == (2, 1000)
    outlets = await office.get(f"/office/reports/outlets?{DAYS}")
    assert (outlets[0]["totals"]["sales"], outlets[0]["bestDish"]) == (37500, "Naan")


async def test_a_bill_that_came_after_closing_is_shown_below_the_report(place, office, admin):
    await place.pay(await place.start("Dal"), 21000)
    assert await office.get(f"/office/reports/z/{TODAY}") is None
    assert (await office.get(f"/office/reports/z?{DAYS}"))[0]["number"] is None
    allowed = await place.agree("close-day")
    assert (await place.till.ask("POST", "/day/allow", **allowed)).is_success
    opening = (await place.till.get("/day"))["open"]["cash"]["opening"]
    await place.till.do("PUT", "/day/cash-count", {"value": 100, "pieces": opening // 10000 + 2})
    await place.till.do("PUT", "/day/cash-count", {"value": 10, "pieces": 1})
    # The office counts a new opening cash only where nobody counted yet.
    settings = (await office.get("/office/settings/payments"))["settings"]
    await office.do("PUT", "/office/settings/payments", settings | {"openingCash": 1})
    assert (await place.till.get("/day"))["open"]["cash"]["opening"] == opening
    closed = await place.till.do("POST", "/day/close")

    late = await place.start("Naan")
    await place.pay(late, 5300)
    await admin("alter table billing.bills disable trigger keeps_its_content")
    await admin(f"update billing.bills set business_day = '{TODAY}' where order_id = '{late['id']}'")
    await admin("alter table billing.bills enable trigger keeps_its_content")
    report = await office.get(f"/office/reports/z/{TODAY}")
    assert (report["number"], report["bills"], report["total"]) == (closed["number"], 1, 21000)
    assert [(bill["till"], bill["amount"]) for bill in report["late"]] == [("Till 1", 5300)]
    line = (await office.get(f"/office/reports/z?{DAYS}"))[0]
    assert (line["number"], line["sales"], line["difference"]) == (closed["number"], 21000, 0)
