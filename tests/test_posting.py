"""Kosh and the owner make a post together: options with reasons, a finished post, and nothing in it that nobody agreed to."""

import uuid

import pytest

from kosh.ai import stand_in
from kosh.assistant.posting import contrast
from tests.conftest import problem
from tests.test_walls import A_POST

TALKS = "/office/post-talks"
ART = {
    "layout": "photo-round", "background": "#1f3b2c", "ink": "#fff4dc", "accent": "#ffb338", "motif": "steam", "typeface": "royal", "kicker": "Tuesday", "badge": "₹199",
    "dishes": ["Dal"], "picture": "A bowl of dal",
}  # fmt: skip
OFFER = "Dal with Naan for ₹199, Tuesday 7 to 9 pm"
OPTION = {"title": "Dal night", "why": "Nobody orders it on a Tuesday.", "offer": OFFER, "dishes": ["Dal", "Naan"], "price": 199}  # fmt: skip
POST = {
    "offer": OFFER, "headline": "Slow dal, soft naan", "lines": "₹199, Tuesday 7 to 9 pm", "headline_hindi": "दाल की शाम", "lines_hindi": "₹199, मंगलवार",
    "caption": "Stirred for hours. Dal with Naan for ₹199 this Tuesday. Call [phone].", "caption_hindi": "घंटों पकी दाल, ₹199 में।", "tags": ["#PuneFood", "no way!", "Dal Lovers"], "art": ART,
}  # fmt: skip


@pytest.fixture
async def office(place):
    return place.restaurant.office


@pytest.fixture
def kosh_says(monkeypatch):
    """The next answers of Gemini. Returns what it was asked."""
    asked = []

    def say(*answers):
        def answer(data, _):
            asked.append(data)
            return {"lookups": [], "reply": "Good idea.", "options": [], "post": None} | answers[min(len(asked), len(answers)) - 1]  # fmt: skip

        monkeypatch.setitem(stand_in.ANSWERS, "post.talk", answer)
        return asked

    return say


async def say(office, chat, said):
    await office.do("POST", f"{TALKS}/{chat}", {"id": str(uuid.uuid4()), "said": said})
    return (await office.get(f"{TALKS}/{chat}"))[-1]


async def test_from_a_wish_to_a_post(office, kosh_says):
    chat = uuid.uuid4()
    asked = kosh_says({"options": [OPTION]}, {"post": POST})
    details = (await office.get("/setup"))["details"]
    await office.do("PUT", "/setup/details", details | {"phone": "02025550147"})

    first = await say(office, chat, "Tuesdays are quiet")
    assert (first["state"], first["post"]) == ("answered", None)
    assert (first["options"][0]["offer"], first["options"][0]["earns"]) == (OFFER, "")
    second = await say(office, chat, "Yes, do that")
    assert asked[1]["talk so far"][0]["your options"] == [{"title": "Dal night", "offer": OFFER}]
    post = second["post"]
    assert post["caption"].endswith("Call 02025550147."), "our server knows the number, not Gemini"
    assert (post["art"]["tags"], len(post["dishes"])) == (["PuneFood", "DalLovers"], 1)

    # The next change starts from this post, and the number is hidden again.
    await say(office, chat, "More festive please")
    assert asked[2]["talk so far"][1]["your post"]["caption"].endswith("Call [phone].")

    # It is kept like any other post, with its design.
    poster = A_POST["poster"] | {"headline": post["headline"], "art": post["art"]}
    own = uuid.uuid4()
    await office.do("PUT", f"/office/posts/{own}", A_POST | {"offer": post["offer"], "poster": poster})
    [saved] = (await office.get("/office/promote"))["posts"]
    assert saved["poster"]["art"] == post["art"]


async def test_what_nobody_agreed_to_goes_back_once(office, kosh_says):
    cheap = OPTION | {"price": 20, "offer": "Dal with Naan for ₹20"}
    invented = OPTION | {"dishes": ["Lobster"], "offer": "Lobster for ₹199"}
    free = OPTION | {"offer": "Dal and free Naan for ₹199"}
    asked = kosh_says({"options": [cheap, invented, free]}, {"options": [OPTION]})
    turn = await say(office, uuid.uuid4(), "Help me")
    wrong = "\n".join(asked[1]["what is wrong with it"])
    assert "the price has to be between" in wrong and "not on the menu: Lobster" in wrong and "something free" in wrong
    assert [option["offer"] for option in turn["options"]] == [OFFER]


async def test_a_post_with_another_price_never_reaches_the_owner(office, kosh_says):
    bad = POST | {"caption": "Dal with Naan for ₹149 this Tuesday."}
    asked = kosh_says({"post": bad})
    turn = await say(office, uuid.uuid4(), OFFER)
    assert (turn["state"], turn["post"]) == ("failed", None)
    assert turn["problem"].startswith("Kosh did not get this right")
    assert len(asked) == 2


async def test_colours_can_always_be_read(office, kosh_says):
    pale = POST | {
        "caption": "Dal with Naan for ₹199 this Tuesday.",
        "art": ART | {"background": "#ffeecc", "ink": "#fff4dc", "accent": "red"},
    }
    kosh_says({"post": pale})
    art = (await say(office, uuid.uuid4(), OFFER))["post"]["art"]
    assert art["background"] == "#ffeecc" and contrast(art["ink"], art["background"]) > 7
    assert art["accent"] == art["ink"]


async def test_a_talk_belongs_to_one_person(place, other_restaurant, office, kosh_says):
    kosh_says({"options": [OPTION]})
    chat = uuid.uuid4()
    await say(office, chat, "Help me")
    theirs = other_restaurant.office
    assert await theirs.get(f"{TALKS}/{chat}") == []
    await say(theirs, chat, "What did they say?")
    assert len(await office.get(f"{TALKS}/{chat}")) == 1
    assert [turn["said"] for turn in await theirs.get(f"{TALKS}/{chat}")] == ["What did they say?"]


async def test_without_ai_there_is_no_talk(office, monkeypatch):
    monkeypatch.setattr("kosh.ai.is_connected", lambda: False)
    await problem(await office.ask("POST", f"{TALKS}/{uuid.uuid4()}", {"id": str(uuid.uuid4()), "said": "x"}), "no-ai")
