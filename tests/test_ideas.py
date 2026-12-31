"""Ideas for the owner: found in four weeks of bills, wanted or not, and what they brought in."""

import uuid
from datetime import date, timedelta

import pytest

from kosh.ai import stand_in
from kosh.assistant.agent import gathering
from kosh.assistant.ideas import deciding, finding, looking, showing
from kosh.core.context import Context
from kosh.counter import store as steps
from kosh.demo.ids import demo_id
from tests.conftest import problem
from tests.test_ai import id_of
from tests.test_sales import BOTH, CALENDAR, TODAY
from tests.test_stock import KG, Store


@pytest.fixture
async def office(place):
    return place.restaurant.office


@pytest.fixture
def few(monkeypatch):
    """Few bills are enough in a test."""
    for name in ("A_FEW", "ENOUGH_BILLS", "WORTHWHILE", "ENOUGH_PEOPLE"):
        monkeypatch.setattr(finding, name, 1)
    monkeypatch.setattr(finding, "NOT_BY_CHANCE", 0)
    monkeypatch.setattr(finding, "SAY_YES", 1)
    monkeypatch.setattr(finding, "COME_BACK", 1)
    monkeypatch.setattr(gathering, "ENOUGH_BILLS", 1)


# The sample restaurant is in the same database, and has a test of its own.
OURS = f"restaurant_id <> '{demo_id('restaurant')}'"


async def move(admin, days, where=OURS):
    """Everything that was sold so far was sold some days earlier."""
    await admin("alter table billing.bills disable trigger keeps_its_content")
    await admin(
        f"update billing.bills set business_day = business_day - {days}, finished_at = finished_at - interval '{days} days' where {where}"
    )
    await admin("alter table billing.bills enable trigger keeps_its_content")


async def look(place, database):
    restaurant = await id_of(database, place.restaurant)
    async with database.transaction(restaurant) as tx:
        outlet = await tx.value("select id from restaurants.outlets")
    return await looking.look(database, restaurant, outlet)


async def waiting(office):
    return (await office.get("/office/ideas?status=waiting"))["ideas"]


def chosen(idea, **changes):
    plan = idea["plan"]
    usual = {
        "message": plan["message"] and plan["message"]["text"], "when": plan["when"], "outlet": plan["outlet"],
        "until": plan["until"], "extra": bool(plan["extra"] and plan["extra"]["on"]),
    }  # fmt: skip
    return usual | changes


@pytest.fixture
async def chai(place, office, admin, few):
    """Three of five Dals had a chai with it, and the last sale was four weeks ago as well as last week."""
    drink = {"id": str(uuid.uuid4()), "name": "Chai", "category": "Drinks", "price": 3000, "food": "veg"}
    await office.do("POST", "/setup/dishes", drink)
    place.dishes = {dish["name"]: dish["code"] for dish in await place.till.get("/menu")}
    await place.pay(await place.start("Naan"), 5300)
    await move(admin, 28)
    for dishes in (["Dal"], ["Dal"], ["Dal", "Chai"]):
        await place.pay(await place.start(*dishes), 21000 if len(dishes) == 1 else 24200)
    await move(admin, 5, f"business_day = '{TODAY}'")


# ---------- two dishes
async def test_dishes_that_go_together_become_an_idea(place, office, database, chai):
    assert await look(place, database) == 1
    [idea] = await waiting(office)
    assert idea["title"] == "Offer Chai with Dal" and idea["what"] == "pair"
    # Three more in four weeks, at 65% of 30 rupees.
    assert (idea["worth"], idea["expected"]) == (6000, "₹60 more a month")
    assert "Write the recipe" in idea["remark"]
    assert (await office.get("/office/counts"))["ideas"] == 1
    # The same idea does not come twice.
    assert await look(place, database) == 0


async def test_an_approved_pair_shows_at_the_till_and_on_the_guest_menu(place, office, database, chai):
    await look(place, database)
    [idea] = await waiting(office)
    path, bill = f"/office/ideas/{idea['id']}", await place.start("Dal")
    assert await place.till.get(f"/bills/{bill['id']}/suggestion") is None
    await problem(await office.ask("POST", f"{path}/approve", chosen(idea, until=str(TODAY))))
    await problem(await office.ask("POST", f"{path}/approve", chosen(idea, outlet="Elsewhere")))
    await office.do("POST", f"{path}/approve", chosen(idea, outlet="All outlets"))
    said = await place.till.get(f"/bills/{bill['id']}/suggestion")
    assert (said["dishName"], [dish["name"] for dish in said["dishes"]]) == ("Dal", ["Chai"])
    restaurant = await id_of(database, place.restaurant)
    async with database.transaction(restaurant) as tx:
        outlet = await tx.value("select id from restaurants.outlets")
        with_dish = await deciding.suggested_with(Context(tx, restaurant, outlet), TODAY, on_the_guest_menu=True)
        assert len(with_dish) == 1
    assert (await office.get(path))["result"]["verdict"] == "too-early"
    await problem(await office.ask("POST", f"{path}/approve", chosen(idea)))
    log = await office.get("/office/activity")
    assert "Approved the idea: Offer Chai with Dal" in str(log)

    await office.do("POST", f"{path}/bring-back")
    assert await place.till.get(f"/bills/{bill['id']}/suggestion") is None
    assert [each["status"] for each in await waiting(office)] == ["waiting"]


async def test_what_an_idea_brought_in(place, office, database, admin, chai):
    await look(place, database)
    [idea] = await waiting(office)
    await office.do("POST", f"/office/ideas/{idea['id']}/approve", chosen(idea))
    # It was approved 15 days ago, and in both weeks since then everybody had a chai.
    await admin(f"update ai.ideas set decided_on = decided_on - 15 where id = '{idea['id']}'")
    for days in (10, 3):
        await place.pay(await place.start("Dal", "Chai"), 24200)
        await move(admin, days, f"business_day = '{TODAY}'")
    found = await office.get("/office/ideas?status=approved")
    [idea] = found["ideas"]
    bars = [bar["value"] for bar in idea["result"]["chart"]["bars"]]
    # The first bills of `chai` are in the second week too: 2 of 4 had one there, when 1 of 3 was usual.
    assert bars == [round((1 - 1 / 3) * 2000), round((2 - 4 / 3) * 2000)]
    assert idea["result"]["actual"] == sum(bars) // 2 * 4
    assert found["earned"]["amount"] == sum(bars)
    assert found["counts"] == {"waiting": 0, "approved": 1, "dismissed": 0}


async def test_a_dismissed_idea_stays_away(place, office, database, chai):
    await look(place, database)
    [idea] = await waiting(office)
    await office.do("POST", f"/office/ideas/{idea['id']}/dismiss", {"because": "Not right for us"})
    assert await look(place, database) == 0 and await waiting(office) == []
    [gone] = (await office.get("/office/ideas?status=dismissed"))["ideas"]
    assert gone["dismissedBecause"] == "Not right for us"
    await office.do("POST", f"/office/ideas/{idea['id']}/bring-back")
    assert len(await waiting(office)) == 1


async def test_nothing_is_said_before_four_weeks(place, office, database, few):
    await place.pay(await place.start("Dal", "Naan"), 26300)
    assert await look(place, database) == 0


async def test_gemini_may_not_change_the_numbers(place, office, database, chai, monkeypatch):
    words = {"reason": "Chai would bring you ₹9,000!", "why": "Dal and chai are good friends."}
    usual = stand_in.ANSWERS["agent.suggest"]

    def says(data, files):
        said = usual(data, files)
        return said | {"ideas": [idea | words for idea in said["ideas"]]}

    monkeypatch.setitem(stand_in.ANSWERS, "agent.suggest", says)
    await look(place, database)
    [idea] = await waiting(office)
    assert "9,000" not in idea["reason"] and idea["why"] == "Dal and chai are good friends."


async def test_only_owners_see_ideas(place, office, database, chai, other_restaurant):
    await look(place, database)
    [idea] = await waiting(office)
    assert await waiting(other_restaurant.office) == []
    assert await other_restaurant.office.get(f"/office/ideas/{idea['id']}") is None
    await problem(await other_restaurant.office.ask("POST", f"/office/ideas/{idea['id']}/bring-back"), "not-found")


# ---------- food that is thrown away
async def test_less_is_ordered_of_what_is_thrown_away(place, office, database, admin, few):
    store = await Store(place).fill()
    await place.pay(await place.start("Naan"), 5300)
    await move(admin, 28)
    # The supplier comes on the next calendar day.
    tomorrow = CALENDAR + timedelta(days=1)
    for _ in range(4):
        wasted = {"itemId": store.paneer, "quantity": 2 * KG, "reason": "Spoiled"}
        await office.do("POST", f"/office/stock/{store.paneer}/adjust", {"thereIs": 9 * KG, "reason": "Counted"})
        await office.do("POST", "/office/wastage", wasted)
        await admin("alter table stock.entries disable trigger all")
        await admin("update stock.entries set business_day = business_day - 7 where kind = 'waste'")
        await admin("alter table stock.entries enable trigger all")
    await admin("alter table stock.entries disable trigger all")
    await admin(
        f"update stock.entries set business_day = business_day + {(tomorrow - TODAY).days} where kind = 'waste'"
    )
    await admin("alter table stock.entries enable trigger all")
    assert await look(place, database) == 1
    [idea] = await waiting(office)
    day = f"{tomorrow:%A}"
    assert idea["title"] == f"Buy 2 kg less Paneer for {day}s"
    # ₹2,560, as an estimate.
    assert idea["worth"] == 260000
    await office.do("POST", f"/office/ideas/{idea['id']}/approve", chosen(idea))
    restaurant = await id_of(database, place.restaurant)
    async with database.transaction(restaurant) as tx:
        outlet = await tx.value("select id from restaurants.outlets")
        kitchen = await steps.kitchen(Context(tx, restaurant, outlet))
        assert kitchen.less == {uuid.UUID(store.paneer): 2 * KG}


# ---------- regulars, and the kitchen
async def test_regulars_are_invited_back(place, office, database, admin, few):
    person = await place.till.do("POST", "/till/customers", {"mobile": "9822000161", "name": "Anil Rao"})
    bill = await place.start("Dal")
    await place.till.do("PUT", f"/bills/{bill['id']}/customer", {"customer": person["id"], "company": None})
    await place.pay(bill, 21000)
    await move(admin, 60)
    await admin(f"update customers.customers set visits = 6, last_visit_at = now() - interval '60 days' where {OURS}")
    await office.do("PUT", f"/office/customers/{person['id']}/consent", {"agreed": True})
    assert await look(place, database) == 1
    [idea] = await waiting(office)
    assert (idea["title"], idea["worth"]) == ("Invite back 1 regulars", 21000)
    assert "Anil" not in str(idea)
    path = f"/office/ideas/{idea['id']}"
    await problem(await office.ask("POST", f"{path}/approve", chosen(idea, message=" ")))
    await office.do("POST", f"{path}/approve", chosen(idea, message="Come back!"))
    [post] = (await office.get("/office/promote"))["posts"]
    assert (post["status"], post["group"], post["caption"]) == ("scheduled", "away", "Come back!")
    await office.do("POST", f"{path}/bring-back")
    assert (await office.get("/office/promote"))["posts"] == []


async def test_a_slow_evening_asks_for_one_more_captain(place, office, database, monkeypatch, admin, few):
    await place.pay(await place.start("Dal"), 21000)
    await move(admin, 28)
    slow = TODAY - timedelta(days=1)

    async def waits(context, first, last, zone, hours):
        days = [first + timedelta(days=ahead) for ahead in range(28)]
        return {day: (10, 31 if day.weekday() == slow.weekday() else 19) for day in days}

    async def evenings(context, period, zone, hours):
        return {slow - timedelta(days=7 * week): (14, 14 * 131000) for week in range(4)}

    monkeypatch.setattr(finding.kitchen, "waits", waits)
    monkeypatch.setattr(finding.figures, "on_days", evenings)
    assert await look(place, database) == 1
    [idea] = await waiting(office)
    assert idea["title"] == f"Add one captain on {slow:%A} evening"
    assert "31 minutes" in idea["reason"] and "19 minutes" in idea["reason"]
    # 4 evenings, 2 more tables, ₹1,310 each, less 35% for food: ₹6,812.
    assert idea["worth"] == 680000
    day = slow + timedelta(days=7)
    monday = day - timedelta(days=day.weekday())

    async def shift():
        roster = await office.get(f"/office/rosters/{monday}")
        return next(row["shifts"][day.weekday()] for row in roster["people"] if row["person"]["name"] == "Pooja Kale")

    before = await shift()
    await office.do("POST", f"/office/ideas/{idea['id']}/approve", chosen(idea))
    assert (before, await shift()) == ("off", "evening")
    await office.do("POST", f"/office/ideas/{idea['id']}/bring-back")
    assert await shift() == "off"


# ---------- cancelled dishes
async def test_the_owner_hears_of_many_cancelled_dishes(place, office, admin):
    await place.pay(await place.start("Dal"), 21000)
    bill = await place.seat("T2", "Dal", "Naan", "Lassi")
    await place.phone.do("POST", f"/bills/{bill['id']}/kots", {})
    lines = (await place.till.get(f"/bills/{bill['id']}"))["lines"]
    for line in lines:
        agreed = await place.agree("cancel-dish", bill["id"], 100000)
        body = {"quantity": 1, "reason": "Guest changed their mind", "wasted": True}
        answer = await place.till.ask("POST", f"/bills/{bill['id']}/lines/{line['id']}/cancel", body, **agreed)
        assert answer.is_success, answer.text
    assert (await office.get(f"/office/dashboard?{BOTH}"))["cancelling"] is None, "too early"
    await move(admin, 28, "state = 'paid'")
    said = (await office.get(f"/office/dashboard?{BOTH}"))["cancelling"]
    assert said == {"by": "Sunita Pawar", "dishes": 3, "amount": 33000, "agreed": 3}


def test_the_next_days_for_a_message():
    monday = date(2026, 12, 28)
    assert list(showing.send_times(monday).values()) == [date(2026, 12, 29), date(2027, 1, 2), date(2027, 1, 4)]
    saturday = date(2027, 1, 2)
    assert showing.send_times(saturday)["Saturday, 11:30 am"] == date(2027, 1, 9)
