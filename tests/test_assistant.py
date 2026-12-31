"""Ask Kosh: what it looks up, what Gemini may see and say, and the changes that wait for the owner's yes."""

import json
import re
import uuid

import pytest

from kosh import ai
from kosh.ai import NoAnswer, stand_in, talks
from kosh.assistant import acting, asking
from kosh.assistant.lookups import QUERIES, look_up
from kosh.assistant.numbers import is_true_to
from kosh.assistant.privacy import Hidden, hide_customers
from kosh.assistant.queries import Lookup
from kosh.core.context import Context
from tests.conftest import problem
from tests.test_ai import id_of
from tests.test_sales import BOTH
from tests.test_stock import KG, Store


@pytest.fixture
async def office(place):
    return place.restaurant.office


async def send(office, question, conversation=None):
    """Tests do the job at once, so the answer is there straight away."""
    conversation, turn = conversation or str(uuid.uuid4()), str(uuid.uuid4())
    path = f"/office/conversations/{conversation}/questions"
    await office.do("POST", path, {"id": turn, "question": question})
    return conversation, turn


async def turn_of(office, turn):
    talks = await office.get("/office/conversations")
    return next(each for talk in talks for each in talk["turns"] if each["id"] == turn)


async def ask(office, question, conversation=None):
    _, turn = await send(office, question, conversation)
    assert await office.get(f"/office/questions/{turn}") == {"state": "answered", "problem": None}
    return await turn_of(office, turn)


def lookup(what, when="today", **more):
    usual = {
        "weekday": "",
        "first": "",
        "last": "",
        "outlet": "",
        "name": "",
        "order": "most",
        "by": "money",
        "from_hour": 0,
        "to_hour": 24,
    }
    return Lookup(**(usual | {"what": what, "when": when} | more))


def gemini_says(monkeypatch, task, **changes):
    """Changes the fixed answer, and remembers what Gemini would have got."""
    seen, before = [], stand_in.ANSWERS[task]

    def say(data, files):
        seen.append(data)
        return dict(before(data, files)) | changes

    monkeypatch.setitem(stand_in.ANSWERS, task, say)
    return seen


# ---------- the numbers
async def test_it_says_the_same_as_the_sales_report(place, office):
    await place.pay(await place.start("Dal", "Naan"), 26300)
    await place.pay(await place.start("Dal"), 21000)
    turn = await ask(office, "How much did we make today?")
    report = await office.get(f"/office/dashboard?{BOTH}")
    assert "47300" in json.dumps(report)
    answer = turn["answer"]
    assert "**₹473**" in answer["text"]
    assert answer["workedOut"]["steps"] and answer["workedOut"]["sources"][0][0] == "Bills"
    assert (answer["workedOutLabel"], turn["outcome"], answer["action"]) == ("How was this worked out?", None, None)
    assert (await ask(office, "आज की बिक्री कितनी हुई?"))["answer"]["workedOutLabel"] == "यह कैसे निकाला?"


async def test_every_query_answers_with_numbers_that_it_found(place, office, database):
    restaurant, outlet = await id_of(database, place.restaurant), None

    async def try_all():
        async with database.transaction(restaurant) as tx:
            outlet = await tx.value("select id from restaurants.outlets")
            context = Context(tx, restaurant=restaurant, outlet=outlet)
            for what in QUERIES:
                for when in ("today", "yesterday", "last-week", "last-30-days"):
                    for name in ("", "Dal", "Rice", "Nothing like it"):
                        found = await look_up(context, lookup(what, when, name=name), [(outlet, "Test")], Hidden())
                        said = json.dumps(found.facts, ensure_ascii=False)
                        assert found.facts and is_true_to(found.plain, [said]), (what, when, found.plain, said)

    await try_all()
    await Store(place).fill()
    person = await place.till.do("POST", "/till/customers", {"mobile": "9822000161", "name": "Anil Rao"})
    bill = await place.start("Dal", "Naan")
    await place.till.do("PUT", f"/bills/{bill['id']}/customer", {"customer": person["id"], "company": None})
    await place.pay(bill, 26300)
    await try_all()
    assert outlet is None


@pytest.mark.parametrize(
    ("text", "is_right"),
    [
        ("You made **₹1,234.50** from 12 bills.", True), ("You made ₹1,235.", True), ("आज ₹१,२३४.५० की बिक्री हुई।", True),
        ("You made ₹1,236.", False), ("You made 1.2 thousand.", False), ("That is double.", False), ("Lagbhag 1 lakh.", False), ("Good job!", True),
        ("You made \u2002f1,234.50.", False), ("You made ⁹1,234.50.", False),
    ],
)  # fmt: skip
def test_gemini_may_only_repeat_numbers(text, is_right):
    assert is_true_to(text, ['{"sales": "₹1,234.50", "bills": "12", "part": "1"}']) is is_right


async def test_an_answer_with_an_invented_number_is_not_shown(place, office, monkeypatch):
    await place.pay(await place.start("Dal"), 21000)
    gemini_says(monkeypatch, "ask.write", text="You made ₹99,999 today!", next=["Why ₹99,999?", "And yesterday?"])
    answer = (await ask(office, "Sales today?"))["answer"]
    assert "₹210" in answer["text"] and "99,999" not in answer["text"] and answer["next"] == []
    gemini_says(monkeypatch, "ask.write", text="You made **₹210** today.", next=["Why ₹99,999?", "And yesterday?"])
    answer = (await ask(office, "Sales today?"))["answer"]
    assert (answer["text"], answer["next"]) == ("You made **₹210** today.", ["And yesterday?"])


async def test_an_answer_that_fails_the_checks_is_written_once_more(place, office, monkeypatch):
    await place.pay(await place.start("Dal"), 21000)
    real, texts = ai.ask, ["कल **₹210** की बिक्री हुई।", "Aaj **₹210** ki sale hui."]

    async def first_in_hindi(database, restaurant, task, data, files=()):
        if task.name == "ask.write":
            return task.answer(text=texts.pop(0), next=[])
        return await real(database, restaurant, task, data, files)

    monkeypatch.setattr(ai, "ask", first_in_hindi)
    assert (await ask(office, "Aaj kitni sale hui?"))["answer"]["text"] == "Aaj **₹210** ki sale hui."


@pytest.mark.parametrize(
    ("question", "guess", "language"),
    [("Kal kitna GST hua?", "hindi", "hinglish"), ("कल कितनी बिक्री हुई?", "hinglish", "hindi"), ("Sales today?", "english", "english")],
)  # fmt: skip
def test_the_letters_say_whether_it_is_hindi(question, guess, language):
    assert asking._language_of(question, guess) == language


async def test_the_words_come_from_kosh_if_gemini_stops_halfway(place, office, monkeypatch):
    await place.pay(await place.start("Dal"), 21000)
    real = ai.ask

    async def only_first(database, restaurant, task, data, files=()):
        if task.name == "ask.write":
            raise NoAnswer("ai-busy", "Busy.")
        return await real(database, restaurant, task, data, files)

    monkeypatch.setattr(ai, "ask", only_first)
    assert "₹210" in (await ask(office, "Sales today?"))["answer"]["text"]


# ---------- what Gemini sees
def test_customers_are_hidden_but_dishes_are_not():
    anil, dal = uuid.uuid4(), uuid.uuid4()
    hidden = Hidden()
    guests = [(anil, "Anil Rao"), (dal, "Dal Singh")]
    text = hide_customers("When did anil rao come? And does Anil like Dal?", guests, ["Dal Makhani"], hidden)
    assert text == "When did [customer-1] come? And does [customer-1] like Dal?"
    assert hidden.show("[customer-1] came. [customer-7]") == "Anil Rao came. [customer-7]"


async def test_gemini_never_sees_a_customer(place, office, monkeypatch):
    person = await place.till.do("POST", "/till/customers", {"mobile": "9822000161", "name": "Anil Rao"})
    bill = await place.start("Dal")
    await place.till.do("PUT", f"/bills/{bill['id']}/customer", {"customer": person["id"], "company": None})
    await place.pay(bill, 21000)
    choose, write = gemini_says(monkeypatch, "ask.choose"), gemini_says(monkeypatch, "ask.write")
    talk, turn = await send(office, "When was Anil Rao here last, 98220 00161?")
    answer = (await turn_of(office, turn))["answer"]
    assert "Anil Rao" in answer["text"]
    assert choose[0]["question"].startswith("When was [customer-1] here last")
    # The next question still knows who that was.
    _, turn = await send(office, "And how much did Anil spend?", talk)
    assert choose[1]["earlier questions"][0]["question"].startswith("When was [customer-1]")
    assert "Anil Rao" in (await turn_of(office, turn))["answer"]["text"]
    sent = ai.quoted({"all": [*choose, *write]})
    assert "Anil" not in sent and "Rao" not in sent and not re.search(r"98220\s?00161", sent)


# ---------- who, and how often
async def test_only_the_owner_asks(place, office, other_restaurant):
    _, turn = await send(office, "Sales today?")
    cashier = await place.till.ask("GET", "/office/conversations")
    assert cashier.status_code == 401
    assert await other_restaurant.office.get("/office/conversations") == []
    await problem(await other_restaurant.office.ask("GET", f"/office/questions/{turn}"), "not-found")


async def test_a_question_that_fails_says_why(place, office, monkeypatch):
    async def busy(*_):
        raise NoAnswer("ai-busy", "Kosh's AI does not answer right now. Try again in a minute.")

    monkeypatch.setattr(ai, "ask", busy)
    _, turn = await send(office, "Sales today?")
    said = await office.get(f"/office/questions/{turn}")
    assert said == {"state": "failed", "problem": "Kosh's AI does not answer right now. Try again in a minute."}
    assert await office.get("/office/conversations") == []

    async def broken(*_):
        raise ZeroDivisionError

    monkeypatch.setattr(ai, "ask", broken)
    _, turn = await send(office, "Sales today?")
    assert (await office.get(f"/office/questions/{turn}"))["problem"].startswith("Something went wrong")


async def test_there_is_a_limit(place, office, monkeypatch):
    monkeypatch.setattr(talks, "ASKED_AT_ONCE", 2)
    await send(office, "Sales today?")
    await send(office, "Sales today?")
    path = f"/office/conversations/{uuid.uuid4()}/questions"
    await problem(await office.ask("POST", path, {"id": str(uuid.uuid4()), "question": "Sales?"}), "too-many")


@pytest.mark.parametrize("question", ["What does Pooja earn?", "How is the other restaurant doing?", "Blah"])
async def test_what_it_cannot_answer(place, office, question):
    answer = (await ask(office, question))["answer"]
    assert answer["text"] in asking.CANNOT.values() and answer["workedOut"] is None


# ---------- changes
async def test_a_price_changes_only_after_a_yes(place, office):
    turn = await ask(office, "Change the price of Dal to 220")
    action = turn["answer"]["action"]
    assert action["title"] == "Change the price of Dal"
    [row] = action["table"]["rows"]
    assert row[1:] == ["₹200", {"text": "₹220", "strong": True}]

    async def price():
        return next(dish["price"] for dish in await place.till.get("/menu") if dish["name"] == "Dal")

    path = f"/office/actions/{turn['id']}"
    assert await price() == 20000
    await office.do("PUT", path, {"numbers": [23000]})
    await office.do("POST", f"{path}/approve", {})
    assert await price() == 23000
    outcome = (await turn_of(office, turn["id"]))["outcome"]
    assert outcome["status"] == "approved" and outcome["text"].endswith("The price is now ₹230.")
    await problem(await office.ask("POST", f"{path}/approve", {}))
    await office.do("POST", f"{path}/undo")
    assert await price() == 20000 and (await turn_of(office, turn["id"]))["outcome"] is None
    await office.do("POST", f"{path}/cancel")
    assert (await turn_of(office, turn["id"]))["outcome"]["status"] == "cancelled"
    await problem(await office.ask("POST", f"{path}/undo"))


async def test_a_price_that_moved_in_between_is_left_alone(place, office):
    turn, later = await ask(office, "Change Dal to 220"), await ask(office, "Change Dal to 210")
    await office.do("POST", f"/office/actions/{later['id']}/approve", {})
    await problem(await office.ask("POST", f"/office/actions/{turn['id']}/approve", {}))


async def test_big_changes_ask_twice(place, office):
    turn = await ask(office, "Change the price of Dal to 100")
    path = f"/office/actions/{turn['id']}/approve"
    said = await problem(await office.ask("POST", path, {}), "ask-again")
    assert said["detail"] == "This price is more than 30% lower than now. Press Approve again if that is right."
    await office.do("POST", path, {"sure": True})


async def test_an_order_is_prepared_saved_and_taken_back(place, office):
    await Store(place).fill()
    turn = await ask(office, "Make an order for rice and paneer")
    action = turn["answer"]["action"]
    assert action["title"] == "Order from Mandi Fresh?"
    assert [row[0] for row in action["table"]["rows"]] == ["Paneer", "Rice"]
    path = f"/office/actions/{turn['id']}"
    await problem(await office.ask("PUT", path, {"numbers": [0, 0]}))
    await office.do("PUT", path, {"numbers": [0, 300]})
    assert await office.get("/office/purchase-orders") == []
    said = await problem(await office.ask("POST", f"{path}/approve", {}), "ask-again")
    assert said["detail"].startswith("This order is for ₹30,000.")
    await office.do("POST", f"{path}/approve", {"sure": True})
    [order] = await office.get("/office/purchase-orders")
    assert [(line["name"], line["quantity"]) for line in order["lines"]] == [("Rice", 300 * KG)]
    text = (await turn_of(office, turn["id"]))["outcome"]["text"]
    assert f"PO {order['number']}" in text and "not connected to WhatsApp" in text
    await office.do("POST", f"{path}/undo")
    assert (await office.get("/office/purchase-orders"))[0]["status"] == "cancelled"


async def test_nothing_is_prepared_for_a_name_that_is_not_there(place, office, monkeypatch):
    wish = {"dish": "Sushi", "outlet": "all", "how": "to", "amount": 300}
    gemini_says(monkeypatch, "ask.choose", price=wish, lookups=[])
    answer = (await ask(office, "Sushi 300"))["answer"]
    assert (answer["action"], answer["text"]) == (None, "I did not find “Sushi” on your menu.")


@pytest.mark.parametrize(
    ("how", "amount", "new"),
    [
        ("to", 45.5, 4550),
        ("more", 10, 21000),
        ("less", 10, 19000),
        ("percent-more", 7, 21400),
        ("percent-less", 5, 19000),
    ],
)
def test_new_prices(how, amount, new):
    assert acting._new_price(acting.PriceWish(dish="Dal", outlet="all", how=how, amount=amount), 20000) == new
