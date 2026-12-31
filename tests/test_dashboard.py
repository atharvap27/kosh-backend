"""The second half of the first page: how the restaurant runs, and what Kosh noticed."""

from datetime import timedelta

from tests.test_agent import cold, gemini, rated  # noqa: F401 - fixtures
from tests.test_ideas import few, look, move, office  # noqa: F401 - fixtures
from tests.test_sales import BOTH, TODAY


async def details(office, days=0):  # noqa: F811
    if not days:
        return await office.get(f"/office/dashboard/details?{BOTH}")
    first, before = TODAY - timedelta(days=days - 1), TODAY - timedelta(days=2 * days - 1)
    return await office.get(
        f"/office/dashboard/details?from={first}&to={TODAY}&beforeFrom={before}&beforeTo={first - timedelta(days=1)}"
    )


async def test_how_the_restaurant_runs(place, office, admin):  # noqa: F811
    empty = await details(office)
    assert (empty["briefing"], empty["expectedToday"], empty["busy"], empty["changes"]) == (None, None, [], [])
    assert empty["runs"]["rating"] == {"now": None, "before": None}
    await place.pay(await place.start("Dal", "Naan"), 26300)
    await cold(admin, stars=3)
    seen = await details(office)
    assert (seen["runs"]["rating"]["now"], seen["runs"]["ratings"]) == (3, 1)
    assert seen["kinds"] == [{"kind": "takeaway", "bills": 1, "sales": 26300}]
    assert seen["busy"] == [], "only whole days count"


async def test_today_is_guessed_from_the_same_weekday(place, office, admin):  # noqa: F811
    for _ in range(3):
        await place.pay(await place.start("Dal", "Naan"), 26300)
        await move(admin, 7)
    seen = await details(office)
    # The last week was better than the weeks before it, which counts for a fifth at most.
    assert seen["expectedToday"] == 26300 * 12 // 10
    [hour] = seen["busy"]
    assert (hour["weekday"], hour["sales"]) == (TODAY.weekday(), 3 * 26300 // 4)


async def test_dishes_that_sell_much_more_or_less(place, office, admin):  # noqa: F811
    for _ in range(6):
        await place.pay(await place.start("Naan"), 5300)
    await move(admin, 8)
    for _ in range(5):
        await place.pay(await place.start("Dal"), 21000)
    seen = await details(office, days=7)
    assert seen["changes"] == [{"name": "Naan", "now": 0, "before": 6}, {"name": "Dal", "now": 5, "before": 0}]


async def test_only_owners_read_what_kosh_noticed(place, office, admin, database, rated, gemini):  # noqa: F811
    gemini()
    await cold(admin)
    await move(admin, 1)
    await admin("update customers.feedback set business_day = business_day - 1 where words = 'Naan was cold'")
    await look(place, database)
    [insight] = (await details(office))["briefing"]["insights"]
    assert (insight["text"], insight["tone"]) == ("A guest got a cold naan.", "bad")
    assert insight["link"] == ["See what guests say", "/customers/feedback"]
