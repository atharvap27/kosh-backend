"""Customers in the Back office: the list, groups, consent, removing someone, points, and contacts from a file."""

import io
import uuid
from datetime import datetime

import pytest
from openpyxl import Workbook

from kosh.core import sheets
from kosh.core.problems import Problem
from kosh.customers.people import birthday
from tests.conftest import problem

NEHA = "9822000198"


@pytest.fixture
async def office(place):
    return place.restaurant.office


async def add(office, mobile=NEHA, name="Neha Deshmukh", agreed=False, **more):
    customer = str(uuid.uuid4())
    details = {"id": customer, "mobile": mobile, "name": name, "birthday": None, "note": "", "agreed": agreed} | more
    await office.do("POST", "/office/customers", details)
    return customer


async def visit(place, customer, *dishes):
    bill = await place.start(*dishes)
    await place.till.do("PUT", f"/bills/{bill['id']}/customer", {"customer": customer})
    total = 31500 if len(dishes) > 1 else 21000
    return await place.pay(bill, total)


async def find(office, text):
    return (await office.ask("GET", "/office/customers", **{"X-Kosh-Find": text})).json()["people"]


async def test_what_kosh_knows_comes_from_the_bills(place, office):
    neha = await add(office, birthday="14 January", note="Less spicy")
    answer = await office.ask("POST", "/office/customers", {"id": str(uuid.uuid4()), "mobile": NEHA, "name": "X", "birthday": None, "note": "", "agreed": False})  # fmt: skip
    assert (await problem(answer))["detail"] == "Neha Deshmukh has this mobile number already."
    for _ in range(3):
        await visit(place, neha, "Dal")
    [row] = await find(office, "00198")
    assert (row["visits"], row["spent"], row["likes"], row["group"], row["birthday"]) == (3, 63000, "Dal", "New", "14 January")  # fmt: skip
    await visit(place, neha, "Dal", "Naan", "Naan")
    page = await office.get(f"/office/customers/{neha}")
    assert (page["group"], page["averageBill"], page["note"]) == ("Regular", 94500 // 4, "Less spicy")
    assert page["favourites"] == [{"dish": "Dal", "times": 4}, {"dish": "Naan", "times": 1}]
    assert page["history"][0]["dishes"] == ["Dal", "Naan"] and page["history"][0]["amount"] == 31500
    # The till sees it too.
    seen = await place.till.do("POST", "/till/customers/find", {"mobile": NEHA})
    assert (seen["group"], seen["likes"]) == ("Regular", "Dal, Less spicy")

    counts = (await office.get("/office/customers"))["counts"]
    assert counts == {"all": 1, "regular": 1, "away": 0, "new": 0}
    assert (await office.get("/office/customers?group=New"))["people"] == []
    assert await find(office, "nobody") == []


async def test_groups(place, office):
    neha = await add(office, agreed=True)
    await add(office, "9822000197", "Rohan")
    await visit(place, neha, "Dal")
    await visit(place, neha, "Dal")
    for rule, people in (
        ({"kind": "visits", "value": 2}, 1),
        ({"kind": "average", "value": 211}, 0),
        ({"kind": "average", "value": 200}, 1),
    ):
        asked = "&".join(f"{name}={value}" for name, value in rule.items())
        assert await office.get(f"/office/customer-groups/count?{asked}") == people
    assert await office.get("/office/customer-groups/count?kind=likes&dish=Dal") == 1
    group = {"id": str(uuid.uuid4()), "name": "Dal lovers", "rule": {"kind": "likes", "dish": "Dal"}}
    await office.do("POST", "/office/customer-groups", group)
    await problem(await office.ask("POST", "/office/customer-groups", group | {"id": str(uuid.uuid4())}))
    *fixed, own = await office.get("/office/customer-groups")
    assert own == group | {"people": 1, "canMessage": 1, "spent": 42000}
    assert [each["id"] for each in fixed] == ["regulars", "away", "new", "big-spenders", "birthdays", "weekday-lunch"]
    await office.do("DELETE", f"/office/customer-groups/{group['id']}")
    assert len(await office.get("/office/customer-groups")) == 6


async def test_yes_to_offers_is_written_down_and_can_be_taken_back(office, database, place):
    neha = await add(office)
    path = f"/office/customers/{neha}"
    for agreed in (True, True, False, True):
        await office.do("PUT", f"{path}/consent", {"agreed": agreed})
        assert (await office.get(path))["agreed"] is agreed
    async with database.transaction() as tx:
        mine = await tx.value("select restaurant_id from identity.owner_of(:mobile)", mobile=place.restaurant.mobile)
    async with database.transaction(mine) as tx:
        rows = await tx.all(
            "select source, person_id is not null as by, ended_at is null as holds from customers.consents order by id"
        )
    assert [tuple(row) for row in rows] == [("office", True, False), ("office", True, True)]


async def test_someone_who_is_removed_leaves_no_trace_but_the_bill(place, office, database):
    neha = await add(office, note="Allergic to nuts", agreed=True)
    bill = await place.start("Dal")
    await place.till.do("PUT", f"/bills/{bill['id']}/customer", {"customer": neha})
    assert await office.do("POST", f"/office/customers/{neha}/messages", {"text": "Your umbrella is here"}) is False
    path = f"/office/customers/{neha}"
    assert "open bill" in (await problem(await office.ask("DELETE", path)))["detail"]
    await place.pay(bill, 21000, "later")
    [owing] = (await office.get("/office/customers"))["owing"]
    assert (owing["id"], owing["name"], owing["amount"]) == (neha, "Neha Deshmukh", 21000)
    assert "still owes ₹210" in (await problem(await office.ask("DELETE", path)))["detail"]
    await place.till.do("POST", f"/till/customers/{neha}/dues/payments", {"mode": "cash", "amount": 21000})
    group = str(uuid.uuid4())
    await place.till.do("POST", "/waitlist", {"id": group, "name": "Neha", "guests": 2, "mobile": NEHA})
    await place.till.do("PUT", f"/waitlist/{group}/left", {"left": True})
    await office.do("DELETE", path)
    assert await office.get(path) is None
    assert (await office.get(f"/office/sales/{bill['id']}"))["bill"]["customer"] is None

    async with database.transaction() as tx:
        mine = await tx.value("select restaurant_id from identity.owner_of(:mobile)", mobile=place.restaurant.mobile)
    async with database.transaction(mine) as tx:
        for table in (
            "customers.customers",
            "messaging.messages",
            "orders.order_requests",
            "floor.waiting_groups",
            "core.audit_log",
        ):
            left = await tx.value(f"select string_agg(t::text, ' ') from {table} t")
            assert not any(word in (left or "") for word in (NEHA, "Neha", "Allergic", "umbrella")), table
    # The number is free for a new customer.
    await add(office)
    said = [line["what"] for line in (await office.get("/office/activity?group=other"))["lines"]]
    assert {"Deleted a customer with their number and notes", "Wrote a message to a customer"} <= set(said)


async def test_points(place, office):
    rules = {"on": True, "rupeesPerPoint": 10, "pointsPerRupee": 4, "useFrom": 0, "expiry": 12}
    await office.do("PUT", "/office/loyalty", rules)
    neha = await add(office)
    await visit(place, neha, "Dal")
    result = await office.get("/office/loyalty")
    assert result == {"settings": rules, "given": 21, "used": 0, "guests": 0}
    await office.do("PUT", "/office/loyalty", rules | {"on": False, "expiry": None})
    assert (await office.get("/office/loyalty"))["settings"]["expiry"] is None


# ---------- contacts from a file
async def send(office, content, name="old customers.csv"):
    headers = {"Idempotency-Key": str(uuid.uuid4()), "Content-Type": "application/octet-stream"}
    return await office.http.post("/office/contacts", content=content, headers=headers, params={"file": name})


CSV = """Customer Name;Phone;DOB;Remarks;Phone 2
Asha;+91 98220 00301;14/01/1990;No onion;
"Rao; Vikram";098220 00302;;=cmd|' /C calc'!A0;
Asha again;9822000301;;;
Known;9822000198;;;
Wrong;12345;;;
"""


async def test_contacts_from_a_csv_file(office):
    await add(office)
    assert await office.get("/office/contacts") is None
    assert (await send(office, CSV.encode())).status_code == 204
    found = await office.get("/office/contacts")
    assert (found["file"], found["rows"], found["ready"], found["known"], found["wrong"]) == (
        "old customers.csv",
        5,
        2,
        2,
        1,
    )
    assert [column["goesTo"] for column in found["columns"]] == [
        "Name",
        "Mobile",
        "Birthday",
        "Notes for staff",
        "Do not use",
    ]
    assert (await office.get("/office/contacts/wrong"))["rows"] == [["Wrong", "12345", "", "", ""]]
    await office.do("PUT", "/office/contacts/columns", {"index": 3, "goesTo": "Name"})
    assert [column["goesTo"] for column in (await office.get("/office/contacts"))["columns"]][:4] == [
        "Do not use",
        "Mobile",
        "Birthday",
        "Name",
    ]
    await office.do("PUT", "/office/contacts/columns", {"index": 0, "goesTo": "Name"})
    assert await office.do("POST", "/office/contacts/people", {"agreed": True}) == 2
    assert await office.get("/office/contacts") is None
    [asha] = await find(office, "98220 00301")
    assert (asha["name"], asha["birthday"], asha["agreed"], asha["visits"], asha["group"]) == (
        "Asha",
        "14 January",
        True,
        0,
        None,
    )
    [vikram] = await find(office, "rao")
    assert (vikram["name"], vikram["mobile"]) == ("Rao; Vikram", "9822000302")


async def test_contacts_from_an_excel_file(office):
    book = Workbook()
    for row in (
        ["Name", "Mobile No", "Birthday"],
        ["Meera", 9822000303, datetime(1988, 3, 5)],
        ["Dev", 919822000304.0, None],
        [None, None, None],
    ):
        book.active.append(row)
    content = io.BytesIO()
    book.save(content)
    assert (await send(office, content.getvalue(), "guests.xlsx")).status_code == 204
    found = await office.get("/office/contacts")
    assert (found["rows"], found["ready"], found["columns"][2]["example"]) == (2, 2, "5 March")
    assert len(found["columns"]) == 3
    await office.do("DELETE", "/office/contacts")
    assert await office.get("/office/contacts") is None


@pytest.mark.parametrize(
    "content", [b"", b"Name,Mobile\n", b"PK\x03\x04 broken", b"\xd0\xcf\x11\xe0 old", b"\0\0\0\nx"]
)
def test_files_that_kosh_cannot_read(content):
    with pytest.raises(Problem):
        sheets.read(content, "contacts")


@pytest.mark.parametrize(
    ("text", "found"),
    [("14 January", (14, 1)), ("14-Jan-1990", (14, 1)), ("January 14", (14, 1)), ("14/01/1990", (14, 1)), ("1990-01-14", (14, 1)),
     ("29 Feb", (29, 2)), ("31/02", None), ("13/13/1990", None), ("soon", None), ("", None), ("1990", None)],
)  # fmt: skip
def test_birthdays(text, found):
    assert birthday(text) == found


async def test_the_owner_sees_who_owes_and_marks_money_as_received(place):
    office = place.restaurant.office
    person = await place.till.do("POST", "/till/customers", {"mobile": "9822000155", "name": "Rohan Kulkarni"})
    for _ in range(2):
        bill = await place.start("Dal")
        await place.till.do("PUT", f"/bills/{bill['id']}/customer", {"customer": person["id"]})
        await place.pay(bill, 21000, "later")
    page = await office.get("/office/dues")
    assert [(each["name"], each["amount"], each["bills"], each["lastPaid"]) for each in page["owing"]] == [
        ("Rohan Kulkarni", 42000, 2, None)
    ]
    assert page["limit"] == 100000
    path = f"/office/customers/{person['id']}/dues/payments"
    await problem(await office.ask("POST", path, {"way": "upi", "amount": 50000}))
    await office.do("POST", path, {"way": "upi", "amount": 30000})
    await office.do("POST", path, {"way": "cash", "amount": 2000})
    page = await office.get("/office/dues")
    assert [(each["amount"], each["bills"]) for each in page["owing"]] == [(10000, 1)]
    assert page["owing"][0]["lastPaid"]
    assert len(page["months"]) == 6
    now = page["months"][0]
    assert (now["added"], now["received"], now["owed"]) == (42000, 32000, 10000)
    log = [line["what"] for line in (await office.get("/office/activity?group=other"))["lines"]]
    assert log[:2] == ["Received ₹20 for old bills by cash", "Received ₹300 for old bills by UPI"]


async def test_the_list_starts_with_the_best_guests(place):
    office = place.restaurant.office
    for mobile, name, dishes in (("9822000161", "Often", ["Lassi"] * 3), ("9822000162", "Rich", ["Dal", "Dal"])):
        person = await place.till.do("POST", "/till/customers", {"mobile": mobile, "name": name})
        for dish in dishes if name == "Often" else [dishes]:
            bill = await place.start(*([dish] if name == "Often" else dish))
            bill = await place.till.do("PUT", f"/bills/{bill['id']}/customer", {"customer": person["id"]})
            await place.pay(bill, 8400 if name == "Often" else 42000)

    async def names(sort):
        return [each["name"] for each in (await office.get(f"/office/customers?sort={sort}"))["people"]]

    assert await names("spent") == ["Rich", "Often"]
    assert await names("visits") == ["Often", "Rich"]
    assert await names("average") == ["Rich", "Often"]
