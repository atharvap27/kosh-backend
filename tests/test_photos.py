"""Photos that Kosh makes of dishes and for posters. A guest sees one only after the owner said yes."""

import base64
import uuid

import httpx
import pytest

from kosh.ai import painter, stand_in
from kosh.settings import get_settings
from tests.conftest import problem

PAGE = "/office/pictures"


@pytest.fixture
async def office(place):
    return place.restaurant.office


async def dishes(office):
    return {dish["name"]: dish for dish in (await office.get("/office/menu"))["dishes"]}


@pytest.fixture
def cloudflare(monkeypatch):
    """Cloudflare's answers, without Cloudflare. Returns what it was asked."""
    asked = []

    def answers(*said):
        def answer(request):
            asked.append(request)
            status, body = said[min(len(asked), len(said)) - 1]
            return httpx.Response(status, json=body)

        settings = get_settings()
        monkeypatch.setattr(settings, "cloudflare_account_id", "account")
        monkeypatch.setattr(settings, "cloudflare_token", type(settings.secret_key)("a-token"))
        monkeypatch.setattr(painter, "transport", httpx.MockTransport(answer))
        return asked

    return answers


def drawn():
    return 200, {"result": {"image": base64.b64encode(painter._sample("x")).decode()}, "success": True}


async def test_a_photo_is_on_the_menu_only_after_a_yes(place, office):
    dal = (await dishes(office))["Dal"]
    before = await office.get(PAGE)
    assert (before["isConnected"], before["isSample"], before["left"], before["photos"]) == (True, True, 50, [])
    await office.do("POST", PAGE, {"dishes": [dal["id"]]})
    page = await office.get(PAGE)
    [made] = page["photos"]
    assert (made["dish"], made["state"], page["left"]) == (dal["id"], "ready", 49)
    assert (await dishes(office))["Dal"]["photo"] is None
    assert (await office.ask("GET", f"/files/{made['photo']}")).content.startswith(b"\xff\xd8\xff")

    # Asking again while it waits makes no second one.
    await office.do("POST", PAGE, {"dishes": [dal["id"]]})
    assert (await office.get(PAGE))["left"] == 49
    await office.do("POST", f"{PAGE}/{made['id']}/use")
    assert (await dishes(office))["Dal"]["photo"] == made["photo"]
    assert (await office.get(PAGE))["photos"] == []
    await problem(await office.ask("DELETE", f"{PAGE}/{made['id']}"))

    # The dish can be saved, and its photo goes away with a new one.
    await office.do("PUT", f"/office/dishes/{dal['id']}/photo", {"photo": None})
    assert (await dishes(office))["Dal"]["photo"] is None
    assert (await office.ask("GET", f"/files/{made['photo']}")).status_code == 404


async def test_a_refused_photo_is_deleted(place, office):
    dal = (await dishes(office))["Dal"]
    await office.do("POST", PAGE, {"dishes": [dal["id"]]})
    [made] = (await office.get(PAGE))["photos"]
    await office.do("DELETE", f"{PAGE}/{made['id']}")
    assert (await office.get(PAGE))["photos"] == []
    assert (await office.ask("GET", f"/files/{made['photo']}")).status_code == 404


async def test_fifty_photos_a_month(place, office, monkeypatch):
    menu = await dishes(office)
    monkeypatch.setattr(get_settings(), "pictures_a_month", 1)
    answer = await office.ask("POST", PAGE, {"dishes": [menu["Dal"]["id"], menu["Naan"]["id"]]})
    await problem(answer, "too-many")
    assert (await office.get(PAGE))["photos"] == []
    await office.do("POST", PAGE, {"dishes": [menu["Dal"]["id"]]})
    assert (await office.get(PAGE))["left"] == 0


async def test_the_words_for_the_painter(place, office, cloudflare, monkeypatch):
    asked = cloudflare(drawn())
    shown = "A copper bowl with thick yellow lentils, a swirl of butter and coriander"
    wrong = "Pieces of chicken in a red gravy in a black iron pan"

    def looks(data, _):
        return {"looks": [{"dish": key, "shows": shown if dish["name"] == "Dal" else wrong} for key, dish in data["dishes"].items()]}  # fmt: skip

    monkeypatch.setitem(stand_in.ANSWERS, "dish.looks", looks)
    menu = await dishes(office)
    await office.do("POST", PAGE, {"dishes": [menu["Dal"]["id"], menu["Naan"]["id"]]})
    assert {photo["state"] for photo in (await office.get(PAGE))["photos"]} == {"ready"}
    said = " ".join(request.content.decode() for request in asked)
    assert shown in said
    assert "chicken" not in said, "Naan is veg"
    assert "The Indian dish Naan" in said
    assert asked[0].headers["authorization"] == "Bearer a-token"
    assert "/accounts/account/ai/run/@cf/" in str(asked[0].url)


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        ((429, {"errors": [{"code": 4006, "message": "you have used up your daily free allocation of 10,000 neurons"}]}), "5:30 am"),
        ((500, {}), "Try again"),
        ((400, {"errors": [{"message": "flagged"}]}), "your own photo"),
        ((200, {"result": {}}), "Try again"),
    ],
)  # fmt: skip
async def test_a_photo_that_does_not_work_out(place, office, cloudflare, answer, words):
    cloudflare(answer, drawn())
    dal = (await dishes(office))["Dal"]
    await office.do("POST", PAGE, {"dishes": [dal["id"]]})
    page = await office.get(PAGE)
    assert (page["photos"][0]["state"], page["left"]) == ("failed", 50)
    assert words in page["photos"][0]["problem"]
    await office.do("POST", PAGE, {"dishes": [dal["id"]]})
    assert (await office.get(PAGE))["photos"][0]["state"] == "ready"


async def test_a_photo_for_a_poster(place, office):
    picture = str(uuid.uuid4())
    await office.do("POST", "/office/posts/pictures", {"id": picture, "shows": "Two glasses of chai in the rain"})
    made = await office.get(f"/office/posts/pictures/{picture}")
    assert made["state"] == "ready"
    poster = {"headline": "Chai", "lines": "", "headlineHindi": "", "linesHindi": "", "design": 0, "dishes": [1, 2], "photo": made["photo"]}  # fmt: skip
    post = {"offer": "Chai at ₹30", "language": "english", "caption": "Chai", "captionHindi": "", "channels": [], "group": None, "poster": poster}  # fmt: skip
    await office.do("PUT", f"/office/posts/{uuid.uuid4()}", post)
    # It is not in the list of dishes.
    assert (await office.get(PAGE))["photos"] == []


async def test_without_a_connection_people_add_their_own(place, office, monkeypatch):
    monkeypatch.setattr(get_settings(), "simulated_ai", False)
    page = await office.get(PAGE)
    assert page["isConnected"] is False
    dal = (await dishes(office))["Dal"]
    answer = await office.ask("POST", PAGE, {"dishes": [dal["id"]]})
    assert (answer.status_code, answer.json()["code"]) == (503, "no-ai")
