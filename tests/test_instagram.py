"""The restaurant's own Instagram account. Meta itself is never asked here: a small copy of it answers."""

import io
import json
import uuid
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from PIL import Image

from kosh.core.times import now
from kosh.promote import instagram, meta
from kosh.settings import Settings, get_settings
from tests.conftest import problem
from tests.test_promote import at, messages, posts, write
from tests.test_walls import _restaurant_id

A_POST_THERE = "https://www.instagram.com/p/Dabc123/"


def poster(kind="JPEG"):
    made = io.BytesIO()
    Image.new("RGB", (64, 64), "#a33b20").save(made, kind)
    return made.getvalue()


@pytest.fixture
async def office(place):
    return place.restaurant.office


class Meta:
    """Answers like Instagram. `says` changes single answers."""

    def __init__(self):
        self.asked, self.says, self.published = [], {}, []

    def __call__(self, request):
        path = request.url.path.removeprefix(f"/{meta.VERSION}")
        values = {
            key: value[0] for key, value in parse_qs(request.content.decode() or request.url.query.decode()).items()
        }
        self.asked.append((request.method, path, values, request.headers.get("authorization")))
        said = self.says.get(path)
        if isinstance(said, list):
            said = said.pop(0) if said else None
        if isinstance(said, Exception):
            raise said
        if said:
            return httpx.Response(said[0], json=said[1])
        if path == "/17/media_publish":
            self.published.append(values["creation_id"])
        return httpx.Response(200, json={
            "/oauth/access_token": {"data": [{"access_token": "short", "user_id": "17", "permissions": meta.SCOPES}]},
            "/access_token": {"access_token": "long", "token_type": "bearer", "expires_in": 5_184_000},
            "/refresh_access_token": {"access_token": "longer", "token_type": "bearer", "expires_in": 5_184_000},
            "/me": {"data": [{"user_id": "17", "username": "tadkahouse"}]},
            "/17/media": {"id": "c1"},
            "/c1": {"status_code": "FINISHED", "id": "c1"},
            "/17/media_publish": {"id": "m1"},
            "/m1": {"permalink": A_POST_THERE, "id": "m1"},
        }[path])  # fmt: skip


@pytest.fixture
def there(monkeypatch):
    """Kosh is registered at Meta, and Meta answers."""
    settings = get_settings()
    monkeypatch.setattr(settings, "instagram_app_id", "990")
    monkeypatch.setattr(settings, "instagram_app_secret", type(settings.secret_key)("app-secret"))
    monkeypatch.setattr(settings, "public_url", "https://kosh.test/")
    monkeypatch.setattr(instagram, "WAITS_BETWEEN", 0)
    copy = Meta()
    monkeypatch.setattr(meta, "transport", httpx.MockTransport(copy))
    return copy


async def connect(office):
    address = (await office.do("POST", "/office/instagram/start"))["address"]
    state = parse_qs(urlsplit(address).query)["state"][0]
    await office.do("POST", "/office/instagram", {"code": "from-meta", "state": state})
    return address


async def send(office, post, *, channels=("instagram",), **more):
    picture = await upload(office, poster())
    body = {"channels": list(channels), "at": None, "picture": picture} | more
    return await office.ask("POST", f"/office/posts/{post}/publish", body)


async def upload(office, content):
    headers = {"Idempotency-Key": str(uuid.uuid4()), "Content-Type": "application/octet-stream"}
    return (await office.http.post("/office/posts/photos", content=content, headers=headers)).json()["id"]


async def result(office, post):
    return (await posts(office))[post]["instagram"]


async def test_a_stand_in_never_says_that_it_posted(office):
    assert await office.get("/office/instagram") == {"state": "off", "username": "", "isSample": True}
    post = await write(office, channels=["instagram"])
    assert (await problem(await send(office, post)))["detail"].startswith("Connect your Instagram account")
    assert (await connect(office)).startswith("/office/instagram?code=sample&state=")
    assert (await office.get("/office/instagram"))["state"] == "connected"
    assert (await send(office, post)).is_success
    assert await result(office, post) == {"state": "sample", "link": "", "problem": None}


async def test_an_approved_post_goes_to_the_own_account(place, office, there, database):
    address = await connect(office)
    asked = parse_qs(urlsplit(address).query)
    assert address.startswith("https://www.instagram.com/oauth/authorize?")
    assert (asked["client_id"], asked["redirect_uri"]) == (["990"], ["https://kosh.test/office/instagram"])
    assert there.asked[0][2] | {"client_secret": ""} == {
        "client_id": "990", "client_secret": "", "grant_type": "authorization_code", "code": "from-meta",
        "redirect_uri": "https://kosh.test/office/instagram",
    }  # fmt: skip
    assert await office.get("/office/instagram") == {"state": "connected", "username": "tadkahouse", "isSample": False}

    art = {
        "layout": "bold-words", "background": "#112233", "ink": "#ffffff", "accent": "#ffcc00", "motif": "none", "typeface": "modern",
        "kicker": "", "badge": "", "picture": "", "tags": ["PuneFood", "Thali"],
    }  # fmt: skip
    drawn = {"headline": "x", "lines": "", "headlineHindi": "", "linesHindi": "", "design": 0, "dishes": [1, 2], "photo": None, "art": art}  # fmt: skip
    post = await write(office, language="both", caption="Thali at ₹999", captionHindi="थाली", channels=["instagram"], poster=drawn)  # fmt: skip
    # Nobody agreed to messages, and nobody has to for this.
    assert (await send(office, post)).is_success
    assert await result(office, post) == {"state": "posted", "link": A_POST_THERE, "problem": None}
    assert (await posts(office))[post]["status"] == "done"
    assert await messages(database, place.restaurant) == []
    [(_, _, sent, key)] = [each for each in there.asked if each[1] == "/17/media"]
    assert (sent["caption"], key) == ("Thali at ₹999\n\nथाली\n\n#PuneFood #Thali", "Bearer long")
    picture = await office.http.get(sent["image_url"].removeprefix("https://kosh.test/api"))
    assert (picture.headers["content-type"], picture.content) == ("image/jpeg", poster())
    lines = json.dumps(await office.get("/office/activity"))
    assert "for Instagram" in lines and "tadkahouse" in lines


async def test_a_second_try_never_posts_twice(place, office, there, database):
    await connect(office)
    post = await write(office, channels=["instagram"])
    there.says["/17/media_publish"] = [httpx.ReadTimeout("slow")]
    await send(office, post)
    assert (await result(office, post))["state"] == "waiting"
    restaurant = await _restaurant_id(database, place.restaurant)
    # It had arrived all the same.
    there.says["/c1"] = (200, {"status_code": "PUBLISHED"})
    await instagram.post(database, restaurant, {"post": post})
    assert await result(office, post) == {"state": "posted", "link": "https://www.instagram.com/tadkahouse/", "problem": None}  # fmt: skip
    assert len([each for each in there.asked if each[1] == "/17/media"]) == 1
    before = len(there.asked)
    await instagram.post(database, restaurant, {"post": post})
    assert len(there.asked) == before


async def test_the_owner_sees_why_it_did_not_work(place, office, there, database):
    await connect(office)
    post = await write(office, channels=["instagram"])
    there.says["/17/media"] = (400, {"error": {"message": "Only photo or video can be accepted.", "code": 9004}})
    await send(office, post)
    assert (await result(office, post))["problem"] == "Instagram did not take this post. Only photo or video can be accepted."  # fmt: skip

    post = await write(office, channels=["instagram"])
    there.says["/17/media"] = (400, {"error": {"message": "Error validating access token", "code": 190}})
    await send(office, post)
    assert "sign in again" in (await result(office, post))["problem"]

    post = await write(office, channels=["instagram"])
    there.says["/17/media"] = (503, {})
    await send(office, post)
    restaurant = await _restaurant_id(database, place.restaurant)
    for _ in range(3):
        with pytest.raises(meta.NotReachable):
            await instagram.post(database, restaurant, {"post": post})
    await instagram.post(database, restaurant, {"post": post})
    assert (await result(office, post))["state"] == "failed"


async def test_a_picture_has_to_be_there(office, there):
    await connect(office)
    post = await write(office, channels=["instagram"])
    assert (await problem(await send(office, post, picture=None)))["detail"].startswith("The poster did not arrive")
    png = await upload(office, poster("PNG"))
    await problem(await send(office, post, picture=png))
    assert not there.published


async def test_a_post_waits_for_its_time(place, office, there, database):
    await connect(office)
    post = await write(office, channels=["instagram"])
    assert (await send(office, post, at=at(hours=2))).is_success
    assert (await result(office, post), there.published) == (None, [])
    await office.do("DELETE", "/office/instagram")
    async with database.transaction(await _restaurant_id(database, place.restaurant)) as tx:
        await tx.run("update promote.posts set goes_at = now() where id = :id", id=post)
        assert await tx.value("select count(*) from promote.instagram_accounts where sealed_token is not null") == 0
    from kosh.counter import offers

    await offers.look_at_posts(database)
    assert await result(office, post) == {
        "state": "failed", "link": "", "problem": "Instagram was disconnected before this post went out.",
    }  # fmt: skip


async def test_connecting_needs_the_same_person_and_a_yes(office, there):
    await office.do("POST", "/office/instagram/start")
    later = round(now().timestamp()) + 600
    for state in ("x", f"{later}.{'0' * 64}", ".", "²."):
        await problem(await office.ask("POST", "/office/instagram", {"code": "x", "state": state}))
    assert not there.asked
    there.says["/oauth/access_token"] = (400, {"error_type": "OAuthException", "code": 400, "error_message": "Matching code was not found"})  # fmt: skip
    address = (await office.do("POST", "/office/instagram/start"))["address"]
    state = parse_qs(urlsplit(address).query)["state"][0]
    said = await problem(await office.ask("POST", "/office/instagram", {"code": "x", "state": state}))
    assert said["detail"] == "Instagram did not connect the account. Matching code was not found"
    there.says["/oauth/access_token"] = httpx.ConnectError("down")
    await problem(await office.ask("POST", "/office/instagram", {"code": "x", "state": state}), "not-reachable")
    assert (await office.get("/office/instagram"))["state"] == "off"


async def test_the_key_is_renewed_before_it_ends(place, office, there, database):
    await connect(office)
    restaurant = await _restaurant_id(database, place.restaurant)

    async def account(**ages):
        async with database.transaction(restaurant) as tx:
            if ages:
                await tx.run("update promote.instagram_accounts set token_ends_at = :ends, renewed_at = now() - interval '2 days'", ends=now() + timedelta(**ages))  # fmt: skip
            return await tx.one("select * from promote.instagram_accounts where ended_at is null")

    assert b"long" not in (await account()).sealed_token
    await instagram.renew(database)
    assert not [each for each in there.asked if each[1] == "/refresh_access_token"]
    await account(days=10)
    there.says["/refresh_access_token"] = [httpx.ConnectError("down")]
    await instagram.renew(database)
    assert (await account()).token_ends_at < now() + timedelta(days=11)
    await instagram.renew(database)
    assert (await account()).token_ends_at > now() + timedelta(days=59)
    assert there.asked[-1][2]["access_token"] == "long"
    await account(days=-1)
    assert (await office.get("/office/instagram"))["state"] == "ended"
    post = await write(office, channels=["instagram"])
    assert "has ended" in (await problem(await send(office, post)))["detail"]


def test_the_server_refuses_half_a_setup():
    good = {"database_url": "x", "secret_key": "x", "place": "laptop", "migrate_database_url": "x"}
    for wrong in (
        {"instagram_app_id": "1"},
        {"instagram_app_id": "1", "instagram_app_secret": "x", "public_url": "http://localhost", "allowed_origins": ""},
        {
            "place": "online",
            "simulated_instagram": True,
            "simulated_payments": False,
            "simulated_ai": False,
            "files_folder": "",
        },
    ):
        with pytest.raises(ValueError, match=r"INSTAGRAM|Instagram"):
            Settings(**good | wrong)
