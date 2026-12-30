"""Attendance, the roster and pay."""

import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from kosh.counter.forgetting import forget_old
from kosh.staff import last_of
from kosh.staff.pay import Worker, half_days, half_up
from tests.conftest import problem
from tests.test_office_access import let_in, manager_signs_in
from tests.test_sales import TODAY
from tests.test_walls import _restaurant_id

LAST_MONTH = (TODAY.replace(day=1) - timedelta(days=1)).replace(day=1)
BEFORE = (LAST_MONTH - timedelta(days=1)).replace(day=1)
DAYS = last_of(LAST_MONTH).day
MONDAY = TODAY - timedelta(days=TODAY.weekday())


def month(day):
    return f"{day:%Y-%m}"


class Team:
    """Four people who joined long ago. Two of them have a pay."""

    def __init__(self, place, database):
        self.place, self.office, self.database = place, place.restaurant.office, database
        self.sunita, self.pooja, self.kavita = place.cashier, place.captain, place.manager

    async def run(self, sql, **values):
        async with self.database.transaction(await _restaurant_id(self.database, self.place.restaurant)) as tx:
            return await tx.all(sql, **values) if sql.startswith("select") else await tx.run(sql, **values)

    async def set_pay(self, person, name, role, monthly, overtime=0, **more):
        body = {"name": name, "role": role, "mobile": "", "pin": None, "monthlyPay": monthly, "overtimePay": overtime}
        await self.office.do("PUT", f"/people/{person}", body | more)

    async def everyone_has_pay(self):
        await self.set_pay(self.sunita, "Sunita Pawar", "Cashier", 1900000, 10000)
        await self.set_pay(self.pooja, "Pooja Kale", "Captain", 1850000)
        for person in await self.office.get("/office/people"):
            if person["monthlyPay"] is None:
                await self.set_pay(person["id"], person["name"], person["role"], 3000000)

    async def mark(self, day, **marks):
        body = {"day": str(day), "marks": {str(getattr(self, name)): mark for name, mark in marks.items()}}
        return await self.office.ask("PUT", "/office/attendance", body)

    async def lines(self, of=LAST_MONTH):
        pay = await self.office.get(f"/office/pay/{month(of)}")
        return {line["person"]["id"]: line for line in pay["lines"]}

    async def add_overtime(self, person, hours, of=LAST_MONTH):
        body = {"person": person, "minutes": round(hours * 60)}
        return await self.office.ask("PUT", f"/office/pay/{month(of)}/overtime", body)

    async def approve(self, of=LAST_MONTH):
        return await self.office.ask("POST", f"/office/pay/{month(of)}/approve", {})


@pytest.fixture
async def team(place, database):
    team = Team(place, database)
    await team.run("update identity.people set joined_on = '2024-01-01'")
    return team


# ---------- attendance
async def test_signing_in_marks_someone_present(team):
    people = {person["name"]: person for person in await team.office.get("/office/people")}
    assert people["Sunita Pawar"]["today"]["mark"] == "present" and people["Sunita Pawar"]["today"]["since"]
    assert people["Kavita Joshi"]["today"] == {"mark": None, "since": None}
    assert (await team.office.get("/office/counts"))["working"] == 3

    # A manager knows better, and a second sign-in changes neither the mark nor the time.
    assert (await team.mark(TODAY, sunita="half", kavita="leave")).is_success
    since = people["Sunita Pawar"]["today"]["since"]
    await team.place.till.sign_in(team.sunita, "1234")
    found = await team.office.get(f"/office/attendance?month={month(TODAY)}")
    assert found["until"] == found["days"][-1] == str(TODAY) and len(found["days"]) == TODAY.day
    rows = {row["person"]["name"]: row for row in found["people"]}
    assert rows["Sunita Pawar"]["marks"][-1] == "half" and rows["Sunita Pawar"]["paidDays"] == 0.5
    assert rows["Sunita Pawar"]["person"]["today"] == {"mark": "half", "since": since}
    assert rows["Kavita Joshi"]["marks"][-1] == "leave"
    assert rows["Pooja Kale"]["marks"][:-1] == [None] * (TODAY.day - 1)


async def test_only_days_that_began_and_people_who_work_here_can_be_marked(team, other_restaurant):
    await problem(await team.mark(TODAY + timedelta(days=2), sunita="present"))
    stranger = await other_restaurant.add_person("Cashier", "1234", "Other Cashier")
    body = {"day": str(TODAY), "marks": {stranger: "absent"}}
    assert (await team.office.ask("PUT", "/office/attendance", body)).status_code == 404
    shift = {"person": stranger, "day": str(TODAY), "shift": "day"}
    assert (await team.office.ask("PUT", "/office/shifts", shift)).status_code == 404
    assert (await team.office.ask("POST", "/office/advances", {"person": stranger, "amount": 100})).status_code == 404
    assert (await team.add_overtime(stranger, 2)).status_code == 404
    paid = {"people": [stranger], "paid": True}
    assert (await team.office.ask("PUT", f"/office/pay/{month(LAST_MONTH)}/paid", paid)).status_code == 404


# ---------- the roster
async def test_a_week_is_planned_copied_and_published(team):
    async def week(monday):
        found = await team.office.get(f"/office/rosters/{monday}")
        return found["published"], {row["person"]["id"]: row["shifts"] for row in found["people"]}

    following = MONDAY + timedelta(days=7)
    assert await week(MONDAY) == (False, dict.fromkeys((await week(MONDAY))[1], ["off"] * 7))
    for person, day, shift in ((team.sunita, 0, "day"), (team.sunita, 6, "evening"), (team.pooja, 5, "evening")):
        change = {"person": person, "day": str(MONDAY + timedelta(days=day)), "shift": shift}
        await team.office.do("PUT", "/office/shifts", change)
    await team.office.do("POST", f"/office/rosters/{following}/copy", {})
    published, shifts = await week(following)
    assert not published and shifts[team.sunita] == ["day", *["off"] * 5, "evening"]
    assert shifts[team.pooja][5] == "evening"

    await team.set_pay(team.sunita, "Sunita Pawar", "Cashier", 1900000, mobile="9822000101")
    for _ in range(2):
        await team.office.do("POST", f"/office/rosters/{following}/publish", {})
    assert (await week(following))[0]
    [message] = await team.run("select mobile, text, state from messaging.messages where kind = 'roster'")
    assert message.mobile == "9822000101" and message.state == "only written down"
    assert message.text.startswith("Namaste Sunita, your shifts at ")
    assert f"{following:%a} {following.day} {following:%b}: 11 am to 7 pm" in message.text

    change = {"person": team.pooja, "day": str(following), "shift": "day"}
    await team.office.do("PUT", "/office/shifts", change)
    assert not (await week(following))[0]
    await problem(await team.office.ask("POST", f"/office/rosters/{MONDAY - timedelta(days=7)}/publish", {}))
    await problem(await team.office.ask("GET", f"/office/rosters/{MONDAY + timedelta(days=1)}"))


# ---------- pay
def test_days_that_count():
    first, last = date(2026, 11, 1), date(2026, 11, 30)

    class Marked:
        def __init__(self, mark):
            self.mark = mark

    def days(worker, **marks):
        return half_days(worker, {first.replace(day=int(day[1:])): Marked(mark) for day, mark in marks.items()}, first, last)  # fmt: skip

    old = Worker(uuid.uuid4(), "Asha", "Cashier", date(2024, 1, 1))
    assert days(old) == 60
    assert days(old, d1="absent", d2="half", d3="leave", d4="off") == 57
    joined = Worker(uuid.uuid4(), "Asha", "Cashier", date(2026, 11, 21))
    # A day that somebody marked before counts, because the owner may add people after they started.
    assert (days(joined), days(joined, d20="present"), days(joined, d20="absent")) == (20, 22, 20)
    left = Worker(uuid.uuid4(), "Asha", "Cashier", date(2024, 1, 1), date(2026, 11, 10))
    assert (days(left), days(left, d11="present")) == (20, 20)
    assert [half_up(each, 2) for each in (1, 2, 3)] == [1, 1, 2]


async def test_pay_follows_the_days_until_it_is_approved(team):
    unknown = await problem(await team.approve())
    assert unknown["detail"].startswith("Enter the monthly pay of ")
    await team.everyone_has_pay()
    await team.mark(LAST_MONTH, sunita="absent")
    await team.mark(LAST_MONTH + timedelta(days=1), sunita="half")
    # The second time replaces the first, and sending it again changes nothing.
    for hours in (3, 6.5, 6.5):
        assert (await team.add_overtime(team.sunita, hours)).is_success
    line = (await team.lines())[team.sunita]
    base = round(19000 * (DAYS - 1.5) / DAYS) * 100
    assert (line["daysPaid"], line["daysInMonth"], line["base"]) == (DAYS - 1.5, DAYS, base)
    assert (line["overtimeHours"], line["overtime"], line["toPay"]) == (6.5, 65000, base + 65000)
    assert (await team.lines())[team.pooja]["toPay"] == 1850000
    await problem(await team.office.ask("POST", f"/office/pay/{month(LAST_MONTH)}/payslips/{team.sunita}/send", {}))
    await problem(await team.approve(TODAY))

    for _ in range(2):
        assert (await team.approve()).is_success
    locked = await problem(await team.mark(LAST_MONTH, sunita="present"))
    assert locked["detail"].endswith("is approved, so its days are locked.")
    locked = await problem(await team.add_overtime(team.sunita, 9))
    assert locked["detail"].endswith("is approved, so its overtime is locked.")
    # A raise counts from the next month that is open.
    await team.set_pay(team.sunita, "Sunita Pawar", "Manager", 2100000, 12000, mobile="9822000101")
    kept = (await team.lines())[team.sunita]
    assert (kept["toPay"], kept["person"]["monthlyPay"], kept["person"]["role"]) == (base + 65000, 1900000, "Cashier")
    assert (await team.lines(TODAY))[team.sunita]["person"]["monthlyPay"] == 2100000

    everyone = list(await team.lines())
    # As a Back office from before sends it, without the days.
    for people, paid in ((everyone, True), (everyone, True), ([team.pooja], False)):
        await team.office.do("PUT", f"/office/pay/{month(LAST_MONTH)}/paid", {"people": people, "paid": paid})
    assert {person for person, each in (await team.lines()).items() if not each["paid"]} == {team.pooja}
    await team.office.do("POST", f"/office/pay/{month(LAST_MONTH)}/payslips/{team.sunita}/send", {})
    [message] = await team.run("select text from messaging.messages where kind = 'payslip'")
    assert message.text.startswith("Namaste Sunita, your pay for ") and "₹650 for overtime" in message.text
    await team.office.do("POST", f"/office/pay/{month(LAST_MONTH)}/exports", {"format": "bank-file"})
    said = [line["what"] for line in (await team.office.get("/office/activity?group=people"))["lines"]]
    name = f"{LAST_MONTH:%B %Y}"
    assert said[0] == f"Exported the pay for {name}, bank file"
    assert said[1:3] == [f"Pay for {name}: 1 person marked not paid", f"Pay for {name}: 4 people marked paid"]
    assert "Pay of Sunita Pawar is ₹21,000 a month and ₹120 for an hour of overtime" in said
    assert [line for line in said if line.startswith("Overtime")] == [
        f"Overtime of Sunita Pawar in {name}: {hours} hours" for hours in ("6.5", "3")
    ]


async def test_a_salary_is_paid_for_some_days(team):
    await team.everyone_has_pay()
    await team.approve()
    path, end = f"/office/pay/{month(LAST_MONTH)}/paid", last_of(LAST_MONTH)
    salary = {
        "paidFrom": str(LAST_MONTH),
        "paidTo": str(end),
        "paidOn": str(TODAY),
        "paidBy": "bank",
        "paidReference": "N33 4",
    }
    pay = {"people": [team.sunita], "paid": True}
    for wrong in ({"paidFrom": str(LAST_MONTH - timedelta(days=1))}, {"paidTo": str(end + timedelta(days=1))},
                  {"paidFrom": str(end), "paidTo": str(LAST_MONTH)}, {"paidOn": str(TODAY + timedelta(days=2))}):  # fmt: skip
        await problem(await team.office.ask("PUT", path, pay | {"salary": salary | wrong}))
    assert (await team.lines())[team.sunita]["salary"] is None
    await team.office.do("PUT", path, pay | {"salary": salary})
    line = (await team.lines())[team.sunita]
    assert line["paid"] and line["salary"] == salary
    await team.office.do("PUT", path, {"people": [team.sunita], "paid": False})
    line = (await team.lines())[team.sunita]
    assert (line["paid"], line["salary"]) == (False, None)


async def test_days_nobody_marked_are_decided_before_the_pay(team, other_restaurant):
    await team.everyone_has_pay()
    path = f"/office/pay/{month(LAST_MONTH)}"
    for number in range(DAYS):
        # Pooja is missing on the first day.
        there = ("sunita", "kavita", "pooja")[: 3 if number else 2]
        await team.mark(LAST_MONTH + timedelta(days=number), **dict.fromkeys(there, "present"))
    chef = next(each["id"] for each in await team.office.get("/office/people") if each["role"] == "Head chef")
    await team.office.do("PUT", f"/people/{chef}", {"name": "Ramesh", "role": "Head chef", "mobile": "", "pin": None, "joinedOn": str(last_of(LAST_MONTH) - timedelta(days=2))})  # fmt: skip
    unmarked = (await team.office.get(path))["unmarked"]
    days = [str(last_of(LAST_MONTH) - timedelta(days=ago)) for ago in (2, 1, 0)]
    assert [(each["name"], each["day"]) for each in unmarked] == [
        ("Pooja Kale", str(LAST_MONTH)),
        *(("Ramesh", day) for day in days),
    ]
    # This month is not over yet.
    assert (await team.office.get(f"/office/pay/{month(TODAY)}"))["unmarked"] == []
    await team.mark(LAST_MONTH, pooja="leave")
    stranger = await other_restaurant.add_person("Cashier", "1234")
    decided = [
        {"person": chef, "day": days[0], "mark": "absent"}, {"person": chef, "day": days[1], "mark": "half"}, {"person": chef, "day": days[2], "mark": "present"},
        # Someone marked these, or they are nobody's business.
        {"person": team.pooja, "day": str(LAST_MONTH), "mark": "absent"}, {"person": stranger, "day": days[0], "mark": "absent"},
    ]  # fmt: skip
    await team.office.do("PUT", f"{path}/days", {"days": decided})
    lines = await team.lines()
    assert (lines[chef]["daysPaid"], lines[team.pooja]["daysPaid"]) == (1.5, DAYS)
    assert (await team.office.get(path))["unmarked"] == []
    said = [line["what"] for line in (await team.office.get("/office/activity?group=people"))["lines"]]
    assert said[0] == f"Decided about 3 days that nobody marked in {LAST_MONTH:%B %Y}"
    await team.approve()
    await problem(await team.office.ask("PUT", f"{path}/days", {"days": decided}))


async def test_only_the_owner_sees_where_a_salary_goes(team, database):
    await team.everyone_has_pay()
    same = ("Sunita Pawar", "Cashier", 1900000, 10000)
    bank = {"way": "bank", "account": "50100123456789", "ifsc": "HDFC0000123", "upiId": ""}
    await team.set_pay(team.sunita, *same, salary=bank)
    await team.set_pay(team.pooja, "Pooja Kale", "Captain", 1850000, salary={"way": "cash"})
    nothing = {"account": "", "ifsc": "", "upiId": ""}
    assert await team.office.get("/office/salary-accounts") == {
        team.sunita: bank,
        team.pooja: {"way": "cash"} | nothing,
    }
    # Without the field, everything stays. The list of people never has the numbers, and neither has the log.
    await team.set_pay(team.sunita, *same)
    everything = str(
        [
            await team.office.get(path)
            for path in ("/office/people", f"/office/pay/{month(LAST_MONTH)}", "/office/activity")
        ]
    )
    assert (
        "50100123456789" not in everything
        and "Changed where the salary of Sunita Pawar goes: bank account" in everything
    )
    rows = await team.run("select way, sealed from staff.salary_accounts order by way")
    assert [row.way for row in rows] == ["bank", "cash"] and b"50100123456789" not in bytes(rows[0].sealed)
    for wrong in ({"account": "123"}, {"ifsc": "HDFC1000123"}, {"account": ""}):
        body = {"name": "Sunita Pawar", "role": "Cashier", "mobile": "", "pin": None, "salary": bank | wrong}
        await problem(
            await team.office.ask("PUT", f"/people/{team.sunita}", body),
            "refused" if wrong == {"account": ""} else "wrong-input",
        )
    # Copied to someone else, it cannot be read.
    await team.run(
        "update staff.salary_accounts set way = 'bank', sealed = (select sealed from staff.salary_accounts where way = 'bank') where way = 'cash'"
    )
    assert set(await team.office.get("/office/salary-accounts")) == {team.sunita}
    await team.set_pay(team.sunita, *same, salary={"way": "upi", "upiId": "sunita@okaxis"})
    assert (await team.office.get("/office/salary-accounts"))[team.sunita]["upiId"] == "sunita@okaxis"
    await team.set_pay(team.sunita, *same, salary={"way": "bank"})
    assert await team.office.get("/office/salary-accounts") == {}
    assert await team.office.get("/office/banks/HDFC0000123") == "Test Bank, Test Branch"
    await problem(await team.office.ask("GET", "/office/banks/nonsense"), "wrong-input")

    roles = await team.office.get("/office/roles")
    for line in roles["permissions"]:
        if line["name"] == "See pay":
            line["allowed"][0] = True
    await team.office.do("PUT", "/office/roles", roles)
    mobile = f"8{team.place.restaurant.mobile[1:]}"
    await team.set_pay(team.kavita, "Kavita Joshi", "Manager", 3200000, mobile=mobile, salary=bank)
    await let_in(team.place, team.kavita)
    manager = await manager_signs_in(team.place, mobile)
    assert (await manager.get(f"/office/pay/{month(LAST_MONTH)}"))["lines"]
    for path in ("/office/salary-accounts", "/office/banks/HDFC0000123"):
        await problem(await manager.ask("GET", path), "not-allowed")

    # The last pay of someone who left still has to go out. After 90 days nobody needs the numbers.
    await team.office.do("DELETE", f"/people/{team.kavita}")
    for days, left in ((89, 1), (91, 0)):
        await team.run(
            f"update identity.people set archived_at = now() - interval '{days} days' where archived_at is not null"
        )
        await forget_old(database)
        assert len(await team.office.get("/office/salary-accounts")) == left


async def test_overtime_is_for_months_that_began_and_people_who_were_there(team):
    await team.everyone_has_pay()
    ahead = last_of(TODAY) + timedelta(days=1)
    assert (await problem(await team.add_overtime(team.sunita, 1, ahead)))["detail"] == "This month is still to come."
    assert (await team.add_overtime(team.sunita, 1.25, TODAY)).is_success
    assert (await team.lines(TODAY))[team.sunita]["overtimeHours"] == 1.25
    for hours in (-1, 800):
        await problem(await team.add_overtime(team.sunita, hours), "wrong-input")
    assert (await team.add_overtime(team.sunita, 0, TODAY)).is_success
    assert (await team.lines(TODAY))[team.sunita]["overtime"] == 0


async def test_days_before_someone_joined_are_not_paid(team):
    await team.everyone_has_pay()
    joined = LAST_MONTH + timedelta(days=9)
    await team.set_pay(team.sunita, "Sunita Pawar", "Cashier", 1900000, joinedOn=str(joined))
    assert (await team.lines())[team.sunita]["daysPaid"] == DAYS - 9
    assert team.sunita not in await team.lines(BEFORE)
    assert (await team.add_overtime(team.sunita, 2, BEFORE)).status_code == 404
    # A change without the date keeps it, and the same date is no news.
    await team.set_pay(team.sunita, "Sunita Pawar", "Cashier", 1900000)
    await team.set_pay(team.sunita, "Sunita Pawar", "Cashier", 1900000, joinedOn=str(joined))
    [person] = [each for each in await team.office.get("/office/people") if each["id"] == team.sunita]
    assert person["joinedOn"] == str(joined)
    said = [line["what"] for line in (await team.office.get("/office/activity?group=people"))["lines"]]
    assert [line for line in said if "joined on" in line] == [f"Sunita Pawar joined on {joined.day} {joined:%B %Y}"]

    body = {"name": "Sunita Pawar", "role": "Cashier", "mobile": "", "pin": None}
    later = body | {"joinedOn": str(TODAY + timedelta(days=2))}
    refused = await problem(await team.office.ask("PUT", f"/people/{team.sunita}", later))
    assert refused["detail"] == "This day is still to come."


async def test_an_advance_that_is_more_than_the_pay_goes_on_to_the_next_month(team):
    await team.everyone_has_pay()
    await problem(await team.office.ask("POST", "/office/advances", {"person": team.pooja, "amount": 1850001}))
    await team.office.do("POST", "/office/advances", {"person": team.pooja, "amount": 1000000})
    line = (await team.lines(TODAY))[team.pooja]
    assert line["advanceOn"] == str(TODAY) and line["advance"] <= 1000000 and line["toPay"] >= 0

    # In an earlier month Pooja took 5,000 and came on two days only.
    await team.run(
        "insert into staff.advances (id, restaurant_id, person_id, kind, amount, day)"
        " select :id, restaurant_id, id, 'given', 500000, :day from identity.people where id = :person",
        id=uuid.uuid4(), day=BEFORE + timedelta(days=9), person=uuid.UUID(team.pooja),
    )  # fmt: skip
    for number in range(2, last_of(BEFORE).day):
        await team.mark(BEFORE + timedelta(days=number), pooja="absent")
    earned = half_up(18500 * 2, last_of(BEFORE).day) * 100
    before = (await team.lines(BEFORE))[team.pooja]
    assert (before["base"], before["advance"], before["toPay"]) == (earned, earned, 0)
    assert (await team.approve(BEFORE)).is_success
    assert (await team.lines(BEFORE))[team.pooja]["toPay"] == 0
    assert (await team.lines())[team.pooja]["advance"] == 500000 - earned


async def test_nobody_loses_pay_or_is_paid_twice(team):
    """Pooja leaves, and Sunita moves to another outlet after the month was approved here."""
    await team.everyone_has_pay()
    await team.office.do("DELETE", f"/people/{team.pooja}")
    await team.run(
        "update identity.people set archived_at = :at where id = :id",
        at=datetime.combine(LAST_MONTH + timedelta(days=9), datetime.min.time(), ZoneInfo("Asia/Kolkata")) + timedelta(hours=15),
        id=uuid.UUID(team.pooja),
    )  # fmt: skip
    assert (await team.lines())[team.pooja]["daysPaid"] == 10
    assert team.pooja not in await team.lines(TODAY)
    assert (await team.approve()).is_success
    baner = str(uuid.uuid4())
    await team.office.do("POST", "/office/outlets", {"id": baner, "name": "Baner"})
    await team.set_pay(team.sunita, "Sunita Pawar", "Cashier", 1900000, outlet=baner)
    assert team.sunita in await team.lines() and team.sunita not in await team.lines(TODAY)
    await team.office.do("PUT", "/office/outlets/chosen", {"id": baner})
    assert list(await team.lines()) == [] and list(await team.lines(TODAY)) == [team.sunita]


async def test_pay_is_only_for_those_who_may_see_it(team):
    await team.everyone_has_pay()
    mobile = f"8{team.place.restaurant.mobile[1:]}"
    await team.set_pay(team.kavita, "Kavita Joshi", "Manager", 3200000, mobile=mobile)
    assert (await let_in(team.place, team.kavita)).is_success
    manager = await manager_signs_in(team.place, mobile)
    assert {person["monthlyPay"] for person in await manager.get("/office/people")} == {None}
    await manager.get(f"/office/rosters/{MONDAY}")
    for method, path, body in (
        ("GET", f"/office/pay/{month(LAST_MONTH)}", None),
        ("POST", f"/office/pay/{month(LAST_MONTH)}/approve", {}),
        ("POST", "/office/advances", {"person": team.sunita, "amount": 100}),
    ):
        await problem(await manager.ask(method, path, body), "not-allowed")
    asked = f"/office/reports/outlets?from={TODAY}&to={TODAY}"
    bill = await team.place.start("Dal")
    await team.place.pay(bill, bill["totals"]["total"] if "totals" in bill else 21000)
    assert (await manager.get(asked))[0]["staffCost"] is None

    # All four came today. The Dal was sold for 200 rupees before GST.
    share = (1900000 + 1850000 + 3200000 + 3000000) / last_of(TODAY).day / 20000
    assert (await team.office.get(asked))[0]["staffCost"] == pytest.approx(share, abs=0.001)
