"""Posts for guests who agreed to offers, and points that run out."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from kosh.counter import offers
from kosh.customers import points
from tests.conftest import problem
from tests.test_customers import add, visit
from tests.test_walls import A_POST, _restaurant_id

NOW = {"channels": ["whatsapp"], "at": None}


@pytest.fixture
async def office(place):
    return place.restaurant.office


async def write(office, **more):
    post = str(uuid.uuid4())
    await office.do("PUT", f"/office/posts/{post}", A_POST | {"channels": ["whatsapp"]} | more)
    return post


async def posts(office):
    return {post["id"]: post for post in (await office.get("/office/promote"))["posts"]}


async def messages(database, office_of):
    async with database.transaction(await _restaurant_id(database, office_of)) as tx:
        return await tx.all("select mobile, text, state from messaging.messages where kind = 'offer' order by mobile")


def at(**ahead):
    return round((datetime.now(UTC) + timedelta(**ahead)).timestamp() * 1000)


async def test_an_offer_goes_only_to_people_who_agreed(place, office, database):
    post = await write(office, language="both", caption="Thali at ₹999", captionHindi="थाली ₹999 में")
    refused = await problem(await office.ask("POST", f"/office/posts/{post}/publish", NOW))
    assert refused["detail"].startswith("Nobody here agreed to offers yet")
    await add(office, "9822000197", "Rohan")
    neha = await add(office, agreed=True)
    page = await office.get("/office/promote")
    assert (page["canMessage"], page["posts"][0]["status"]) == (1, "draft")

    assert await office.do("POST", f"/office/posts/{post}/publish", NOW) is False
    [message] = await messages(database, place.restaurant)
    assert (message.mobile, message.text) == ("9822000198", "Thali at ₹999\n\nथाली ₹999 में")
    # There is no connection to WhatsApp, so Kosh must not say that it was sent.
    assert message.state == "only written down"
    done = (await posts(office))[post]
    assert (done["status"], done["written"], done["sent"]) == ("done", 1, 0) and done["at"] <= at()

    # It cannot be changed, sent again or deleted.
    for method, path, body in (
        ("PUT", "", A_POST), ("POST", "/publish", NOW), ("POST", "/unschedule", {}), ("DELETE", "", None),
    ):  # fmt: skip
        await problem(await office.ask(method, f"/office/posts/{post}{path}", body))
    lines = (await office.get("/office/activity"))["lines"]
    assert lines[0]["what"] == "Approved the offer x for 1 person"

    # Without the tick, the next offer leaves the guest out.
    await office.do("PUT", f"/office/customers/{neha}/consent", {"agreed": False})
    await problem(await office.ask("POST", f"/office/posts/{await write(office)}/publish", NOW))


async def test_a_post_waits_for_its_time(place, office, database):
    await add(office, agreed=True)
    rohan = await add(office, "9822000197", "Rohan", agreed=True)
    post = await write(office)
    for wrong in (at(minutes=-1), at(days=80)):
        await problem(await office.ask("POST", f"/office/posts/{post}/publish", NOW | {"at": wrong}))
    later = at(hours=3)
    await office.do("POST", f"/office/posts/{post}/publish", NOW | {"at": later})
    assert ((await posts(office))[post]["status"], (await posts(office))[post]["at"]) == ("scheduled", later)
    assert (await office.get("/office/counts"))["scheduledPosts"] == 1
    await problem(await office.ask("DELETE", f"/office/posts/{post}"))
    await office.do("POST", f"/office/posts/{post}/unschedule", {})
    assert ((await posts(office))[post]["status"], (await posts(office))[post]["at"]) == ("draft", None)

    await office.do("POST", f"/office/posts/{post}/publish", NOW | {"at": later})
    await offers.look_at_posts(database)
    assert await messages(database, place.restaurant) == []
    # Someone who took the yes back in the meantime gets nothing.
    await office.do("PUT", f"/office/customers/{rohan}/consent", {"agreed": False})
    await _set(database, place, "update promote.posts set goes_at = now()")
    await asyncio.gather(offers.look_at_posts(database), offers.look_at_posts(database))
    assert [row.mobile for row in await messages(database, place.restaurant)] == ["9822000198"]
    assert (await posts(office))[post]["status"] == "done"
    assert (await office.get("/office/counts"))["scheduledPosts"] == 0


async def test_a_large_group_takes_more_than_a_day(place, office, database, monkeypatch):
    monkeypatch.setattr(offers, "MOST_A_DAY", 2)
    for number in range(5):
        await add(office, f"982200010{number}", f"Guest {number}", agreed=True)
    first, second = await write(office), await write(office)
    for post in (first, second):
        await office.do("POST", f"/office/posts/{post}/publish", NOW)
    found = await posts(office)
    assert [(found[post]["status"], found[post]["written"]) for post in (first, second)] == [
        ("sending", 2),
        ("sending", 0),
    ]
    # Not before the next morning.
    await offers.look_at_posts(database)
    assert len(await messages(database, place.restaurant)) == 2
    # Kosh only counts the messages of one day, so a higher limit stands for the next day.
    for most, written in ((4, 4), (6, 5)):
        monkeypatch.setattr(offers, "MOST_A_DAY", most)
        await _set(database, place, f"update promote.posts set goes_at = now() where id = '{first}'")
        await offers.look_at_posts(database)
        assert (await posts(office))[first]["written"] == written
    assert (await posts(office))[first]["status"] == "done"
    assert len({row.mobile for row in await messages(database, place.restaurant)}) == 5


async def test_a_group_stays_as_long_as_a_post_waits_for_it(place, office, database):
    neha = await add(office, agreed=True)
    await add(office, "9822000197", "Rohan", agreed=True)
    await visit(place, neha, "Dal")
    group = str(uuid.uuid4())
    await office.do("POST", "/office/customer-groups", {"id": group, "name": "Came", "rule": {"kind": "visits", "value": 1}})  # fmt: skip
    post = await write(office, group=group)
    await office.do("POST", f"/office/posts/{post}/publish", NOW | {"at": at(hours=3)})
    await problem(await office.ask("DELETE", f"/office/customer-groups/{group}"))
    await office.do("POST", f"/office/posts/{post}/publish", NOW)
    assert [row.mobile for row in await messages(database, place.restaurant)] == ["9822000198"]
    await office.do("DELETE", f"/office/customer-groups/{group}")


async def test_who_may_and_which_channels(place, office):
    post = await write(office)
    answer = await office.ask("POST", f"/office/posts/{post}/publish", {"channels": ["instagram"], "at": None})
    assert answer.status_code == 422
    dish = (await office.get("/office/promote"))["dishes"][0]
    assert dish["cost"] is None and set(dish) == {"code", "name", "food", "popular", "photo", "cost"}
    await office.do("DELETE", f"/office/posts/{post}")
    assert await posts(office) == {}


async def _set(database, place, sql):
    async with database.transaction(await _restaurant_id(database, place.restaurant)) as tx:
        await tx.run(sql)


async def test_points_run_out_once(place, office, database):
    settings = (await office.get("/office/loyalty"))["settings"]
    await office.do("PUT", "/office/loyalty", settings | {"on": True, "expiry": 6})
    neha = await add(office)
    mine = await _restaurant_id(database, place.restaurant)
    async with database.transaction(mine) as tx:
        for months, given, kind in ((8, 50, "earned"), (7, -20, "used"), (1, 10, "earned")):
            await tx.run(
                "insert into customers.points_entries (id, restaurant_id, customer_id, points, kind, at)"
                " values (:id, :mine, :neha, :points, :kind, now() - make_interval(months => :months))",
                id=uuid.uuid4(), mine=mine, neha=uuid.UUID(neha), points=given, kind=kind, months=months,
            )  # fmt: skip
    await asyncio.gather(points.let_run_out(database), points.let_run_out(database))
    await points.let_run_out(database)
    assert (await office.get(f"/office/customers/{neha}"))["points"] == 10
    async with database.transaction(mine) as tx:
        assert await tx.value("select sum(points) from customers.points_entries where kind = 'expired'") == -30
