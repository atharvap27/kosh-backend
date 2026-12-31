"""Guests who stopped coming: who they are, what Kosh writes to each of them, and what comes of it."""

from datetime import timedelta

import pytest

from kosh.ai import stand_in
from tests.conftest import problem
from tests.test_customers import add, visit
from tests.test_ideas import look, move
from tests.test_sales import TODAY

UNTIL, OTHER = (f"{day.day} {day:%B}" for day in (TODAY + timedelta(days=21), TODAY + timedelta(days=5)))


@pytest.fixture
async def office(place):
    return place.restaurant.office


@pytest.fixture
def words(monkeypatch):
    """What Gemini writes next, and what it was asked."""
    asked = []

    def say(*messages):
        def answer(data, _):
            asked.append(data)
            return {"messages": [{"reason": "They came often.", "percent": None} | message for message in messages]}

        monkeypatch.setitem(stand_in.ANSWERS, "customers.win-back", answer)
        return asked

    return say


async def came_each_week(place, admin, customer, times=4):
    for _ in range(times):
        await visit(place, customer, "Dal")
        await _earlier(admin, 7)


async def _earlier(admin, days):
    await move(admin, days)
    await admin(f"update customers.customers set last_visit_at = last_visit_at - interval '{days} days'")


async def test_kosh_writes_to_guests_who_are_missing(place, office, admin):
    neha = await add(office, agreed=True)
    await came_each_week(place, admin, neha)
    fine = await office.get("/office/customers/overview")
    assert (fine["known"], fine["missing"]) == (1, 0), "a week is their usual time"
    await _earlier(admin, 14)

    seen = await office.get("/office/customers/overview")
    assert (seen["missing"], seen["missingAgreed"], seen["missingAMonth"]) == (1, 1, 21000 * 30 // 7)
    assert seen["topSpenders"] == [{"id": neha, "name": "Neha Deshmukh", "visits": 4, "amount": 84000}]
    await office.do("POST", "/office/invitations")
    page = await office.get("/office/invitations")
    [message] = page["invitations"]
    assert (page["isWriting"], page["problem"], message["state"], message["percent"]) == (False, None, "waiting", 10)
    assert message["message"].startswith("Hello Neha, it has been a while! Here is 10% off your next bill until ")
    assert "{" not in message["message"]
    till = await place.till.do("POST", "/till/customers/find", {"mobile": message["mobile"]})
    assert till["offer"] is None, "nothing was promised yet"

    await office.do("PUT", f"/office/invitations/{message['id']}", {"message": "Neha, come by! 10% off."})
    await office.do("POST", f"/office/invitations/{message['id']}/sent")
    till = await place.till.do("POST", "/till/customers/find", {"mobile": message["mobile"]})
    assert till["offer"].startswith("10% off until ")
    answer = await office.ask("POST", f"/office/invitations/{message['id']}/sent")
    assert answer.status_code == 404, "once is enough"

    # Kosh leaves them alone now, and sees that they came back.
    await office.do("POST", "/office/invitations")
    assert "Nobody new is missing" in (await office.get("/office/invitations"))["problem"]
    await visit(place, neha, "Dal", "Naan", "Naan")
    [message] = (await office.get("/office/invitations"))["invitations"]
    assert (message["message"], message["cameBack"] is not None, message["spent"]) == ("Neha, come by! 10% off.", True, 31500)  # fmt: skip


async def test_gemini_gets_one_chance_to_correct_itself(place, office, admin, monkeypatch):
    asked = []

    def answer(data, _):
        asked.append(data)
        name = "{name}" if len(asked) > 1 else "you"
        return {"messages": [{"guest": "G1", "reason": "Often here.", "percent": None, "message": f"Hello {name}!"}]}

    monkeypatch.setitem(stand_in.ANSWERS, "customers.win-back", answer)
    await came_each_week(place, admin, await add(office, agreed=True))
    await _earlier(admin, 14)
    await office.do("POST", "/office/invitations")
    assert asked[1]["mistakes in your last answer"] == {"G1": ["the name is not there once"]}
    [message] = (await office.get("/office/invitations"))["invitations"]
    assert message["message"] == "Hello Neha!"


async def test_only_guests_who_agreed_get_a_message(place, office, admin, words):
    asked = words()
    await came_each_week(place, admin, await add(office))
    await _earlier(admin, 14)
    await office.do("POST", "/office/invitations")
    page = await office.get("/office/invitations")
    assert (page["missing"], page["missingAgreed"], page["invitations"], asked) == (1, 0, [], [])


async def test_gemini_never_sees_a_name_and_learns_from_older_messages(place, office, admin, words):
    asked = words({"guest": "G1", "message": "Hello {name}, we miss you."})
    neha = await add(office, agreed=True)
    await came_each_week(place, admin, neha)
    await _earlier(admin, 14)
    await office.do("POST", "/office/invitations")
    assert "Neha" not in str(asked) and "98220" not in str(asked)
    guest = asked[0]["guests"]["G1"]
    assert (guest["usual days between two visits"], guest["days since the last visit"], guest["usually has"]) == (7, 21, ["Dal"])  # fmt: skip
    [message] = (await office.get("/office/invitations"))["invitations"]
    await office.do("POST", f"/office/invitations/{message['id']}/sent")
    await visit(place, neha, "Dal")
    await _earlier(admin, 70)
    await admin("update customers.invitations set decided_at = decided_at - interval '70 days'")
    await office.do("POST", "/office/invitations")
    [past] = asked[1]["what came of older messages"]
    assert (past["messages sent"], past["guests who came back"]) == (1, 1)
    assert past["a message that worked"] == "Hello {name}, we miss you."


@pytest.mark.parametrize(
    "message",
    [
        {"message": "Hello, no name in here."},
        {"message": f"Hello {{name}}, 40% off until {UNTIL}.", "percent": 40},
        {"message": "Hello {name}, 15% off.", "percent": 15},
        {"message": f"Hello {{name}}, here is a present until {UNTIL}."},
        {"message": f"Hello {{name}}, 5% off until {OTHER}.", "percent": 5},
        {"message": "Hello {name}, you came 12 times."},
        {"message": "Hello {name}, look at www.example.com"},
        {"message": "Hello {name}.", "reason": "They spent 9,999 in all."},
        {"message": "Hello {name}.", "guest": "G7"},
    ],
)
async def test_messages_that_are_not_right_are_left_out(place, office, admin, words, message):
    words({"guest": "G1"} | message)
    await came_each_week(place, admin, await add(office, agreed=True))
    await _earlier(admin, 14)
    await office.do("POST", "/office/invitations")
    page = await office.get("/office/invitations")
    assert (page["invitations"], page["problem"]) == ([], "Kosh did not find good words this time. Try again.")


async def test_the_look_of_the_night_writes_once_a_week(place, office, admin, database):
    await came_each_week(place, admin, await add(office, agreed=True), times=12)
    await _earlier(admin, 14)
    await look(place, database)
    [message] = (await office.get("/office/invitations"))["invitations"]
    await office.do("DELETE", f"/office/invitations/{message['id']}")
    await admin("update customers.invitations set decided_at = decided_at - interval '90 days'")
    await look(place, database)
    assert (await office.get("/office/invitations"))["invitations"] == [], "not again in the same week"


async def test_a_removed_guest_takes_the_message_along(place, office, admin):
    neha = await add(office, agreed=True)
    await came_each_week(place, admin, neha)
    await _earlier(admin, 14)
    await office.do("POST", "/office/invitations")
    await office.do("DELETE", f"/office/customers/{neha}")
    page = await office.get("/office/invitations")
    assert (page["invitations"], page["missing"]) == ([], 0)


async def test_kosh_writes_five_times_a_day(office):
    for _ in range(5):
        await office.do("POST", "/office/invitations")
    assert (await problem(await office.ask("POST", "/office/invitations"), "too-many"))["status"] == 429
