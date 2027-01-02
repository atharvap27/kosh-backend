"""Guests at the door: who gets which table, and when."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from kosh.assistant.agent.gathering import lookup_of
from kosh.assistant.lookups import look_up
from kosh.assistant.privacy import Hidden
from kosh.core.context import Context
from kosh.counter.waitlist import Group, Spot, minutes_left, plan
from tests.conftest import problem
from tests.test_walls import _restaurant_id

NOW = datetime(2027, 1, 2, 15, 12, tzinfo=UTC)


def group(name, guests):
    return Group(uuid.uuid4(), name, guests, NOW)


def planned(groups, spots, stay=60):
    """Such as {"Neha": ("T5", 0)}."""
    plans, next_group = plan(groups, spots, lambda _: stay)
    return {each.name: (plans[each.id].table, plans[each.id].minutes) for each in groups}, plans, next_group


# ---------- plain rules
def test_a_saturday_evening():
    """Picture 34: Rahul came first, but his group does not fit at the table that is free."""
    rahul, neha, kulkarni = group("Rahul", 4), group("Neha", 2), group("Kulkarni", 6)
    spots = [Spot("T3", 4, "paying", 5), Spot("T5", 2), Spot("T7", 4, "eating", 20), Spot("T9", 6, "eating", 30)]
    found, plans, next_group = planned([rahul, neha, kulkarni], spots)
    assert found == {"Rahul": ("T3", 5), "Neha": ("T5", 0), "Kulkarni": ("T9", 30)}
    assert plans[neha.id].why == "Rahul has waited longer, but 4 people do not fit at T5."
    # One or two people could get T7 in 20 minutes, or T5 in an hour.
    assert next_group == [20, 20, 20, 20, 90, 90]


def test_a_big_table_waits_for_a_big_group():
    rahul, kulkarni = group("Rahul", 4), group("Kulkarni", 6)
    spots = [Spot("T3", 4, "paying", 10), Spot("T9", 6)]
    found, plans, _ = planned([rahul, kulkarni], spots)
    assert found == {"Rahul": ("T3", 10), "Kulkarni": ("T9", 0)}
    assert plans[kulkarni.id].why == "Rahul has waited longer. T3 is planned for them."
    # Nobody else needs it, so it does not stay empty.
    assert planned([rahul], spots)[0] == {"Rahul": ("T9", 0)}
    # With a small table free, the reason is the bigger group.
    found, plans, _ = planned([rahul, kulkarni], [Spot("T8", 5), Spot("T9", 6)])
    assert found == {"Rahul": ("T8", 0), "Kulkarni": ("T9", 0)}
    assert plans[rahul.id].why == "Rahul has waited longest."
    assert plans[kulkarni.id].why == "Everyone who waited longer has a table."


def test_a_big_group_has_other_tables_too():
    priya, kulkarni = group("Priya", 2), group("Kulkarni", 6)
    found, _, _ = planned([priya, kulkarni], [Spot("T9", 6), Spot("T10", 8)])
    assert found == {"Priya": ("T9", 0), "Kulkarni": ("T10", 0)}


def test_more_groups_than_tables_take_turns():
    groups = [group(f"Group {number}", 2) for number in range(4)]
    found, _, next_group = planned(groups, [Spot("T1", 2), Spot("T2", 2, "eating", 15)], stay=40)
    assert found == {"Group 0": ("T1", 0), "Group 1": ("T2", 15), "Group 2": ("T1", 40), "Group 3": ("T2", 55)}
    assert next_group == [80, 80]


def test_a_group_that_fits_nowhere_is_told_at_once():
    found, _, next_group = planned([group("Joshi", 10), group("Neha", 2)], [Spot("T1", 2), Spot("T9", 6)])
    assert found == {"Joshi": (None, 0), "Neha": ("T1", 0)}
    assert len(next_group) == 6
    assert planned([group("Neha", 2)], [])[0] == {"Neha": (None, 0)}


def test_an_evening_full_of_guests_is_planned_quickly():
    groups = [group(f"Group {number}", 1 + number % 7) for number in range(60)]
    spots = [Spot(f"T{number}", 2 + number % 3 * 2, "eating", number) for number in range(80)]
    started = datetime.now(UTC)
    found, _, _ = planned(groups, spots)
    assert datetime.now(UTC) - started < timedelta(seconds=1)
    assert sum(table is None for table, _ in found.values()) == 60 // 7
    first_turn = [table for table, minutes in found.values() if table and minutes < 60]
    assert len(first_turn) == len(set(first_turn))


@pytest.mark.parametrize(
    ("sat", "asked", "kitchen", "left"),
    [
        (10, None, "cooking", 50), (55, None, "cooking", 20), (90, None, "served", 10), (20, None, "served", 40),
        (30, 4, "served", 6), (30, 25, "served", 2), (70, None, None, 20),
    ],
)  # fmt: skip
def test_when_a_table_will_be_free(sat, asked, kitchen, left):
    from types import SimpleNamespace

    def ago(minutes):
        return None if minutes is None else NOW - timedelta(minutes=minutes)

    order = SimpleNamespace(opened_at=ago(sat), asked_at=ago(asked), lines=[SimpleNamespace(kitchen=kitchen)] if kitchen else [])  # fmt: skip
    assert minutes_left(order, None, NOW, 60, 10) == left
    if asked:
        order.asked_at = None
        assert minutes_left(order, ago(asked), NOW, 60, 10) == left


# ---------- with a restaurant
class Door:
    def __init__(self, place):
        self.place, self.phone, self.till = place, place.phone, place.till

    async def add(self, name, guests, mobile="", device=None, **more):
        found = {"id": str(uuid.uuid4()), "name": name, "guests": guests, "mobile": mobile, **more}
        await (device or self.phone).do("POST", "/waitlist", found)
        return found["id"]

    async def groups(self, device=None):
        found = await (device or self.phone).get("/waitlist")
        return {each["name"]: each for each in found["groups"]}

    async def seats(self, *seats):
        office = self.place.restaurant.office
        area = (await office.get("/setup"))["areas"][0]
        await office.do("PUT", "/setup/areas", [area | {"tables": len(seats), "seats": list(seats)}])


@pytest.fixture
async def door(place):
    return Door(place)


async def test_from_the_door_to_the_table(door, place):
    await door.seats(4, 2)
    await place.seat("T1", "Dal")
    await door.add("Rahul", 4, "98220 00177", note="Near the window")
    neha = await door.add("Neha", 2, device=door.till)
    waiting = await door.groups()
    assert list(waiting) == ["Rahul", "Neha"]
    assert waiting["Rahul"] | {"id": "", "cameAt": 0} == {
        "id": "", "name": "Rahul", "guests": 4, "mobile": "9822000177", "note": "Near the window", "cameAt": 0, "table": "T1", "minutes": 60, "why": "",
    }  # fmt: skip
    assert (waiting["Neha"]["table"], waiting["Neha"]["minutes"]) == ("T2", 0)
    assert waiting["Neha"]["why"] == "Rahul has waited longer, but 4 people do not fit at T2."
    # The same list at the till.
    assert await door.groups(door.till) == waiting

    bill = str(uuid.uuid4())
    await door.phone.do("POST", f"/waitlist/{neha}/seat", {"id": bill, "table": "T2"})
    assert list(await door.groups()) == ["Rahul"]
    seated = await door.phone.get(f"/bills/{bill}")
    assert (seated["tableId"], seated["guests"], seated["customer"]) == ("T2", 2, None)


async def test_a_seated_guest_with_a_number_becomes_a_customer(door, admin_rows):
    rahul = await door.add("Rahul", 4, "9822000177")
    bill = str(uuid.uuid4())
    await door.till.do("POST", f"/waitlist/{rahul}/seat", {"id": bill, "table": "T3"})
    customer = (await door.till.get(f"/bills/{bill}"))["customer"]
    assert (customer["name"], customer["mobile"]) == ("Rahul", "9822000177")
    # Offers need a yes of their own.
    assert await admin_rows(f"select 1 from customers.consents where customer_id = '{customer['id']}'") == []
    # Whoever is known already keeps the name that the restaurant knows.
    again = await door.add("R. Sharma", 2, "9822000177")
    bill = str(uuid.uuid4())
    await door.phone.do("POST", f"/waitlist/{again}/seat", {"id": bill, "table": "T4"})
    assert (await door.phone.get(f"/bills/{bill}"))["customer"]["name"] == "Rahul"


async def test_two_people_seat_the_same_group(door):
    rahul = await door.add("Rahul", 4)
    await door.phone.do("POST", f"/waitlist/{rahul}/seat", {"id": str(uuid.uuid4()), "table": "T3"})
    again = await door.till.ask("POST", f"/waitlist/{rahul}/seat", {"id": str(uuid.uuid4()), "table": "T4"})
    assert (await problem(again))["detail"] == "Rahul already has a table."
    gone = await door.till.ask("PUT", f"/waitlist/{rahul}/left", {"left": True})
    assert (await problem(gone))["detail"] == "Rahul already has a table."
    neha = await door.add("Neha", 2)
    taken = await door.phone.ask("POST", f"/waitlist/{neha}/seat", {"id": str(uuid.uuid4()), "table": "T3"})
    assert (await problem(taken))["detail"] == "This table is taken."
    assert list(await door.groups()) == ["Neha"]


async def test_a_double_tap_adds_one_group(door):
    key = uuid.uuid4()
    body = {"id": str(uuid.uuid4()), "name": "Rahul", "guests": 4, "mobile": "", "note": ""}
    for _ in range(2):
        assert (await door.phone.ask("POST", "/waitlist", body, key=key)).is_success
    assert len(await door.groups()) == 1


async def test_they_left_and_came_back(door):
    rahul = await door.add("Rahul", 4)
    await door.add("Neha", 2)
    await door.phone.do("PUT", f"/waitlist/{rahul}/left", {"left": True})
    assert list(await door.groups()) == ["Neha"]
    # A tap by mistake: they keep their place.
    await door.phone.do("PUT", f"/waitlist/{rahul}/left", {"left": False})
    assert list(await door.groups()) == ["Rahul", "Neha"]


async def test_the_bill_on_the_table_shortens_the_wait(door, place):
    await door.seats(4)
    bill = await place.seat("T1", "Dal")
    await door.phone.do("POST", f"/bills/{bill['id']}/kots", {})
    await door.add("Rahul", 4)
    assert (await door.groups())["Rahul"]["minutes"] == 60
    await place.paper(bill)
    found = await door.phone.get("/waitlist")
    assert found["groups"][0]["minutes"] == 10
    assert found["tables"] == [{"table": "T1", "seats": 4, "state": "paying", "minutes": 10}]
    assert found["nextGroup"] == [70, 70, 70, 70]


async def test_it_learns_how_long_guests_stay(door, place, admin):
    await door.seats(2, 4)
    for minutes in (30, 34, 35, 36, 200):
        bill = await place.seat("T1", "Dal")
        await place.pay(bill, 21000)
        await admin(f"update orders.orders set opened_at = closed_at - interval '{minutes} minutes' where id = '{bill['id']}'")  # fmt: skip
    await place.seat("T1", "Dal")
    await door.add("Neha", 2)
    await door.phone.do("POST", "/tables/T2/seat", {"id": str(uuid.uuid4()), "guests": 4, "captain": None, "customer": None})  # fmt: skip
    found = await door.phone.get("/waitlist")
    # Two people stay 35 minutes here. Of four people it knows nothing yet.
    assert {each["table"]: each["minutes"] for each in found["tables"]} == {"T1": 35, "T2": 60}


async def test_yesterdays_groups_are_gone(door, admin):
    rahul = await door.add("Rahul", 4)
    await admin(f"update floor.waiting_groups set came_at = now() - interval '26 hours' where id = '{rahul}'")
    assert await door.groups() == {}


async def test_who_may_see_it(door, place, other_restaurant):
    rahul = await door.add("Rahul", 4, "9822000177")
    assert (await place.kitchen.ask("GET", "/waitlist")).status_code == 403
    owner = await place.restaurant.office.ask("GET", "/waitlist")
    assert not owner.is_success
    manager = await other_restaurant.add_person("Manager", "9876")
    theirs = await other_restaurant.pair()
    await theirs.sign_in(manager, "9876")
    assert (await theirs.get("/waitlist"))["groups"] == []
    for method, path, body in (("PUT", "left", {"left": True}), ("POST", "seat", {"id": str(uuid.uuid4()), "table": "T1"})):  # fmt: skip
        assert (await theirs.ask(method, f"/waitlist/{rahul}/{path}", body)).status_code == 404
    assert list(await door.groups()) == ["Rahul"]


async def test_what_gemini_reads_at_night(door, place, database, admin):
    await door.seats(4)
    bill = await place.seat("T1", "Dal")
    await place.pay(bill, 21000)
    neha, rahul = await door.add("Neha", 2, "9822000199"), await door.add("Rahul", 4)
    await door.phone.do("PUT", f"/waitlist/{neha}/left", {"left": True})
    await door.phone.do("POST", f"/waitlist/{rahul}/seat", {"id": str(uuid.uuid4()), "table": "T1"})
    await admin(f"update floor.waiting_groups set came_at = ended_at - interval '25 minutes' where id in ('{neha}', '{rahul}')")  # fmt: skip
    restaurant = await _restaurant_id(database, place.restaurant)
    outlet = uuid.UUID((await place.restaurant.office.get("/office/outlets"))["current"]["id"])
    async with database.transaction() as tx:
        await tx.enter_restaurant(restaurant)
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        today = datetime.now(UTC).date()
        wish = lookup_of("waitlist", today - timedelta(days=2), today + timedelta(days=1))
        found = await look_up(context, wish, [(outlet, "Main")], Hidden())
    assert found.facts["the waitlist"] == "2 groups, 1 of them left after 25 minutes, 1 got a table after 25 minutes"
    assert found.facts["by size"] == ["1 or 2 people: 1 group, 1 of them left after 25 minutes", "3 or 4 people: 1 group, 1 got a table after 25 minutes"]  # fmt: skip
    assert found.facts["guests at tables"] == ["1 time 2 guests at a table for 4"]
    assert found.plain.startswith("**1 of 2 groups** left without a table")
    assert not {"Neha", "Rahul", "9822000199"} & set(str(found).replace(",", " ").split())


async def test_seats_are_kept_when_areas_change(door, place):
    office = place.restaurant.office
    await door.seats(2, 4, 6)
    area = (await office.get("/setup"))["areas"][0]
    assert area["seats"] == [2, 4, 6]
    # An app from before the seats says nothing about them.
    await office.do("PUT", "/setup/areas", [{name: area[name] for name in ("id", "name", "letter")} | {"tables": 4}])
    assert (await office.get("/setup"))["areas"][0]["seats"] == [2, 4, 6, 4]
    assert [each["seats"] for each in await door.till.get("/tables")] == [2, 4, 6, 4]
    wrong = await office.ask("PUT", "/setup/areas", [area | {"seats": [0, 4, 6]}])
    assert wrong.status_code == 422
