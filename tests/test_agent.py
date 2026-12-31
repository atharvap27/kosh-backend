"""Kosh thinks for itself: ideas of any kind, checked, carried out, measured, and learned from."""

import pytest

from kosh.ai import stand_in
from kosh.assistant.agent import gathering, measures
from tests.conftest import problem
from tests.test_ideas import chosen, few, look, move, office, waiting  # noqa: F401 - fixtures
from tests.test_sales import TODAY

IDEA = {
    "area": "kitchen", "title": "Send naans out first", "reason": "One guest wrote that the naan was cold.", "why": "Naan gets cold quickly. It has to leave the kitchen first.",
    "steps": ["Bake naans last and carry them out within 2 minutes"], "saw": [{"fact": "F4", "says": "A guest wrote “Naan was cold”"}], "action": "kitchen-note",
    "finding": "", "dishes": ["Naan"], "text": "Naans leave the kitchen first. Guests got them cold.", "price": 0, "new_dish": None,
    "measure": "complaints", "measure_dish": "", "measure_reason": "cold",
}  # fmt: skip
INSIGHT = {"text": "A guest got a cold naan.", "tone": "bad", "facts": ["F4"]}


@pytest.fixture
def gemini(monkeypatch):
    """What Gemini says next, and what it was asked."""
    asked = []

    def say(*ideas, insights=(INSIGHT,), closer=()):
        def suggest(data, _):
            asked.append(data)
            return {"insights": list(insights), "ideas": [IDEA | idea for idea in ideas]}

        def look_closer(data, _):
            asked.append(data)
            lookups = [gathering.lookup_of(what, TODAY, TODAY).model_dump() for what in closer] if len(data["facts"]) == len(gathering.FIRST) else []  # fmt: skip
            return {"noticed": ["naan"], "lookups": lookups}

        monkeypatch.setitem(stand_in.ANSWERS, "agent.suggest", suggest)
        monkeypatch.setitem(stand_in.ANSWERS, "agent.look", look_closer)
        return asked

    return say


@pytest.fixture
async def rated(place, few):  # noqa: F811
    """One guest paid and got a cold naan."""
    bill = await place.start("Dal", "Naan")
    await place.pay(bill, 26300)


async def cold(admin, days=0, stars=2, reasons="{cold}", times=1):
    """Ratings of so many days ago, for the newest paid bills."""
    await admin(
        "insert into customers.feedback (order_id, restaurant_id, outlet_id, stars, reasons, words, business_day, is_public, shows_name)"
        f" select b.order_id, b.restaurant_id, b.outlet_id, {stars}, '{reasons}', 'Naan was cold', b.business_day, true, false"
        f" from billing.bills b where b.state = 'paid' and b.business_day = '{TODAY}'::date - {days}"
        " and b.order_id not in (select order_id from customers.feedback)"
        f" and b.restaurant_id in (select restaurant_id from orders.orders order by opened_at desc limit 1) limit {times}"
    )


async def found(place, office, database, admin):  # noqa: F811
    await cold(admin)
    await move(admin, 1)
    await admin("update customers.feedback set business_day = business_day - 1 where words = 'Naan was cold'")
    count = await look(place, database)
    return count, await waiting(office)


# ---------- thinking
async def test_a_complaint_becomes_a_note_for_the_kitchen(place, office, database, admin, rated, gemini):  # noqa: F811
    asked = gemini({}, closer=["payments"])
    count, [idea] = await found(place, office, database, admin)
    assert count == 1
    # It looked closer once, and read the words of the guest.
    assert len(asked) == 3 and len(asked[-1]["facts"]) == len(gathering.FIRST) + 1
    assert "Naan was cold" in str(asked[0]["facts"]["F4"])
    assert (idea["what"], idea["kind"], idea["worth"]) == ("kitchen-note", "Better food", None)
    assert idea["expected"] == "Fewer guests say: food was cold"
    assert idea["saw"] == ["A guest wrote “Naan was cold”"] and len(idea["steps"]) == 1
    message = idea["plan"]["message"]["text"]
    assert message == IDEA["text"]

    path = f"/office/ideas/{idea['id']}"
    await office.do("POST", f"{path}/approve", chosen(idea, message="Naans first!"))
    assert [note["note"] for note in await place.till.get("/kitchen/notes")] == ["Naans first!"]
    result = (await office.get(path))["result"]
    assert result["verdict"] == "too-early" and result["measured"]["label"] == "Of 100 ratings, food was cold"
    await office.do("POST", f"{path}/bring-back")
    assert await place.till.get("/kitchen/notes") == []


@pytest.mark.parametrize(
    ("wrong", "why"),
    [
        ({"reason": "9 guests wrote that the naan was cold."}, "has a number"),
        ({"dishes": ["Pizza"]}, "not on the menu: Pizza"),
        ({"saw": [{"fact": "F99", "says": "Something"}]}, "saw has to name"),
        ({"text": ""}, "write the note"),
        ({"why": "[customer-1] was angry."}, "hidden name"),
        ({"action": "change-price", "price": 500}, "more than 30%"),
        ({"measure": "dish-sales", "measure_dish": "Pizza"}, "cannot be measured"),
        ({"steps": ["Offer it for ₹199"]}, "a step has an amount"),
    ],
)
async def test_a_wrong_idea_goes_back_once_and_never_reaches_the_owner(place, office, database, admin, rated, gemini, wrong, why):  # noqa: F811  # fmt: skip
    asked = gemini(wrong)
    count, ideas = await found(place, office, database, admin)
    assert (count, ideas) == (0, [])
    assert why in str(asked[-1]["what is wrong with it"])


async def test_a_salad_joins_the_dish(place, office, database, admin, rated, gemini):  # noqa: F811
    dal = next(dish for dish in await place.till.get("/menu") if dish["name"] == "Dal")
    price = dal["price"] // 100 + 20
    gemini({"action": "change-dish", "area": "menu", "dishes": ["Dal"], "text": "Dal with a fresh salad", "price": price, "measure": "dish-sales", "measure_dish": "Dal"})  # fmt: skip
    _, [idea] = await found(place, office, database, admin)
    assert idea["plan"]["price"] == {"label": "Price", "amount": price * 100}
    path = f"/office/ideas/{idea['id']}"
    await problem(await office.ask("POST", f"{path}/approve", chosen(idea)))
    await office.do("POST", f"{path}/approve", chosen(idea, price=price * 100, extra=True))

    async def dal_now():
        return next(dish for dish in await place.till.get("/menu") if dish["name"] == "Dal")

    assert (await dal_now())["price"] == price * 100
    assert (await place.till.get("/kitchen/notes"))[0]["note"] == "Dal is now: Dal with a fresh salad"
    await office.do("POST", f"{path}/bring-back")
    assert (await dal_now())["price"] == dal["price"]


async def test_a_new_set_is_on_the_menu(place, office, database, admin, rated, gemini):  # noqa: F811
    prices = {dish["name"]: dish["price"] // 100 for dish in await place.till.get("/menu")}
    together = prices["Dal"] + prices["Naan"]
    new = {"name": "Dal Thali", "description": "Dal with naan and salad", "price": together - 1, "category": "Meals", "food": "veg", "made_of": ["Dal", "Naan"]}  # fmt: skip
    asked = gemini({"action": "new-dish", "area": "menu", "new_dish": new | {"price": together + 50}})
    assert (await found(place, office, database, admin))[1] == []
    assert "together" in str(asked[-1]["what is wrong with it"])
    gemini({"action": "new-dish", "area": "menu", "new_dish": new})
    assert await look(place, database) == 1
    [idea] = await waiting(office)
    path = f"/office/ideas/{idea['id']}"
    await office.do("POST", f"{path}/approve", chosen(idea, price=(together - 1) * 100))
    assert "Dal Thali" in [dish["name"] for dish in await place.till.get("/menu")]
    await office.do("POST", f"{path}/bring-back")
    assert "Dal Thali" not in [dish["name"] for dish in await place.till.get("/menu")]


async def test_without_an_answer_the_own_findings_stay(place, office, database, admin, rated, monkeypatch):  # noqa: F811
    monkeypatch.setitem(stand_in.ANSWERS, "agent.suggest", lambda *_: {"wrong": "shape"})
    monkeypatch.setattr("kosh.ai.WAITS_BETWEEN", 0)
    count, _ = await found(place, office, database, admin)
    assert count == 0
    listed = await office.get("/office/ideas?status=waiting")
    assert "does not answer" in listed["problem"] and not listed["isLooking"]


# ---------- learning
async def test_kosh_learns_from_what_worked_and_what_did_not(place, office, database, admin, rated, gemini, monkeypatch):  # noqa: F811  # fmt: skip
    monkeypatch.setattr(measures, "ENOUGH_RATINGS", 1)
    asked = gemini({})
    _, [idea] = await found(place, office, database, admin)
    await office.do("POST", f"/office/ideas/{idea['id']}/approve", chosen(idea))
    await admin(f"update ai.ideas set decided_on = decided_on - 16 where id = '{idea['id']}'")
    await admin("update customers.feedback set business_day = business_day - 20 where words = 'Naan was cold'")
    # Since then a guest was happy.
    await place.pay(await place.start("Dal", "Naan"), 26300)
    await move(admin, 2, f"business_day = '{TODAY}'")
    await cold(admin, days=2, stars=5, reasons="{}")
    gemini()
    await look(place, database)
    [lesson] = await office.get("/office/ideas/lessons")
    assert lesson["kind"] == "worked"
    assert lesson["text"] == "“Send naans out first” worked. Of 100 ratings, food was cold: 100 before, 0 after."
    result = (await office.get(f"/office/ideas/{idea['id']}"))["result"]
    assert (result["verdict"], result["measured"]["after"]) == ("better", "0")
    # The next time it reads that before it thinks.
    asked.clear()
    await look(place, database)
    assert asked[0]["what Kosh learned here"] == {"L1": lesson["text"]}

    await office.do("DELETE", f"/office/ideas/lessons/{lesson['id']}")
    await look(place, database)
    assert await office.get("/office/ideas/lessons") == [], "the owner said that it is not right"


async def test_kosh_remembers_what_the_owner_says(place, office, database, admin, rated, gemini):  # noqa: F811
    gemini({})
    _, [idea] = await found(place, office, database, admin)
    path = f"/office/ideas/{idea['id']}"
    await office.do("POST", f"{path}/dismiss", {"because": "We have a new tandoor"})
    await office.do("POST", "/office/ideas/lessons", {"text": "We never sell alcohol"})
    said = [lesson["text"] for lesson in await office.get("/office/ideas/lessons")]
    assert said == ["We never sell alcohol", "The owner did not want “Send naans out first”: We have a new tandoor"]
    # The same idea does not come again, however it is worded.
    asked = gemini({"title": "Serve naan at once"})
    assert await look(place, database) == 0
    assert "suggested before" in str(asked[-1]["what is wrong with it"])
    await office.do("POST", f"{path}/bring-back")
    assert len(await office.get("/office/ideas/lessons")) == 1


async def test_an_owner_can_ask_for_a_new_look(place, office, few):  # noqa: F811
    for _ in range(3):
        await office.do("POST", "/office/ideas/look")
        listed = await office.get("/office/ideas?status=waiting")
        assert (listed["isLooking"], listed["problem"]) == (False, None)
    await problem(await office.ask("POST", "/office/ideas/look"), "too-many")
