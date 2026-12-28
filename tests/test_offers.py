"""Offers that Kosh suggests for a post, and the words that Gemini writes."""

import uuid
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from kosh import ai
from kosh.ai import NoAnswer, stand_in
from kosh.assistant import writing
from kosh.assistant.ideas import offers
from kosh.promote import suggested
from tests.conftest import problem
from tests.test_ideas import few, look, move  # noqa: F401 - a fixture
from tests.test_sales import TODAY


@pytest.fixture
async def office(place):
    return place.restaurant.office


async def write(office, offer):
    wording = str(uuid.uuid4())
    await office.do("POST", "/office/posts/words", {"id": wording, "offer": offer})
    return await office.get(f"/office/posts/words/{wording}")


# ---------- finding
def test_the_next_festival():
    assert offers.festival_soon(date(2026, 12, 28)) == (date(2026, 12, 31), "New Year's Eve")
    assert offers.festival_soon(date(2027, 10, 20)) == (date(2027, 10, 29), "Diwali")
    assert offers.festival_soon(date(2027, 6, 1)) is None


@pytest.mark.parametrize(
    ("price", "cut", "new"), [(28000, 15, 22900), (20000, 10, 17900), (2000, 15, 1700), (50000, 10, 44900)]
)
def test_a_nice_price_is_never_far_below(price, cut, new):
    assert offers.nice_price(price, cut) == new
    assert new >= price * 0.7


async def test_a_quiet_lunch_and_a_festival_become_offers(place, office, database, admin, monkeypatch, few):  # noqa: F811
    await place.pay(await place.start("Dal", "Naan"), 26300)
    await move(admin, 28)
    await place.pay(await place.start("Dal"), 21000)
    await place.pay(await place.start("Dal", "Lassi"), 29400)
    await move(admin, 3, f"business_day = '{TODAY}'")

    async def lunches(context, period, zone, hours):
        return {period.first + timedelta(days=ahead): 420000 if (period.first + timedelta(days=ahead)).weekday() == 1 else 800000 for ahead in range(28)}  # fmt: skip

    monkeypatch.setattr(offers.figures, "by_hour_of_day", lunches)
    monkeypatch.setattr(offers, "festival_soon", lambda today: (today + timedelta(days=3), "Diwali"))
    await look(place, database)
    festival, lunch = (await office.get("/office/promote"))["ideas"]
    # Lassi is as dear as the middle of the menu, so it counts as something to eat here.
    assert festival["offer"].startswith("Diwali: Dal and Lassi at ₹249") and festival["expected"] == ""
    assert lunch["offer"] == "Lassi at ₹68, every Tuesday, 12 to 3 pm" or lunch["offer"].startswith(
        "Dal at ₹169, every Tuesday"
    )
    assert lunch["reason"] == "On Tuesdays, lunch brings in ₹4,200. On other days it is ₹8,000."
    assert lunch["expected"] == "About ₹3,800 a month expected"

    await office.do("POST", f"/office/offers/{lunch['id']}/refuse")
    await look(place, database)
    assert [each["id"] for each in (await office.get("/office/promote"))["ideas"]] == [festival["id"]]
    await office.do("POST", "/office/offers/restore", {"id": lunch["id"]})
    await office.do("POST", "/office/offers/restore", {"id": None})
    assert len((await office.get("/office/promote"))["ideas"]) == 2


async def test_an_offer_belongs_to_one_restaurant(office, other_restaurant):
    path = f"/office/offers/{uuid.uuid4()}/refuse"
    await problem(await other_restaurant.office.ask("POST", path), "not-found")


async def test_a_quiet_lunch_by_the_clock(place, database, admin):
    """The figures behind it: only lunch counts."""
    from kosh.billing import figures
    from kosh.billing.figures import Period
    from kosh.core.context import Context
    from tests.test_ai import id_of

    await place.pay(await place.start("Dal"), 21000)
    at = datetime.combine(TODAY, time(13, 30), ZoneInfo("Asia/Kolkata"))
    await admin("alter table billing.bills disable trigger keeps_its_content")
    restaurant = await id_of(database, place.restaurant)
    for moment, amount in ((at, {TODAY: 21000}), (at + timedelta(hours=2), {})):
        await admin(
            f"update billing.bills set finished_at = '{moment.isoformat()}' where restaurant_id = '{restaurant}'"
        )
        async with database.transaction(restaurant) as tx:
            outlet = await tx.value("select id from restaurants.outlets")
            context, period = Context(tx, restaurant, outlet), Period([outlet], TODAY, TODAY)
            assert await figures.by_hour_of_day(context, period, "Asia/Kolkata", offers.LUNCH) == amount
    await admin("alter table billing.bills enable trigger keeps_its_content")


# ---------- words
async def test_gemini_writes_a_post_with_our_phone_number(place, office, monkeypatch):
    seen = []

    def say(data, files):
        seen.append(data)
        return {**POST, "caption": "Dal at ₹179 this Sunday. Call [phone]."}

    monkeypatch.setitem(stand_in.ANSWERS, "post.words", say)
    # Without a number of its own, a restaurant gets no sentence about calling.
    assert (await write(office, "Dal at ₹179, this Sunday"))["state"] == "failed"
    details = (await office.get("/setup"))["details"]
    await office.do("PUT", "/setup/details", details | {"phone": "020 0000 0147"})
    said = await write(office, "Dal at ₹179, this Sunday")
    assert said["words"]["caption"] == "Dal at ₹179 this Sunday. Call 020 0000 0147."
    assert "phone" not in seen[0] and seen[1]["phone"] == "[phone]"


POST = {
    "headline": "Dal Sunday", "lines": "₹179\nThis Sunday", "headline_hindi": "दाल रविवार", "lines_hindi": "₹179, इस रविवार",
    "caption": "Dal at ₹179 this Sunday.", "caption_hindi": "इस रविवार दाल ₹179 में।",
}  # fmt: skip


@pytest.mark.parametrize(
    "wrong",
    [
        {"caption": "Dal at ₹149 this Sunday."}, {"caption": "Dal at ₹179 with free Lassi."}, {"caption_hindi": "₹179 में दाल, लस्सी मुफ़्त!"},
        {"headline": "x" * 41}, {"caption": ""}, {"lines": "50% off"},
    ],
)  # fmt: skip
def test_words_that_promise_more_are_refused(wrong):
    offer = "Dal at ₹179, this Sunday"
    assert writing.checked(writing.PostWords(**POST), offer, ["Tadka House"])
    assert writing.checked(writing.PostWords(**(POST | wrong)), offer, ["Tadka House"]) is None


async def test_the_app_hears_that_there_are_no_words(place, office, monkeypatch):
    async def busy(*_):
        raise NoAnswer("ai-busy", "Busy")

    monkeypatch.setattr(ai, "ask", busy)
    assert await write(office, "Dal at ₹179") == {"state": "failed", "words": None}
    monkeypatch.setattr(suggested, "WORDINGS_A_DAY", 1)
    body = {"id": str(uuid.uuid4()), "offer": "Dal"}
    await problem(await office.ask("POST", "/office/posts/words", body), "too-many")
