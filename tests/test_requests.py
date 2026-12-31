"""Repeated requests, other websites, the live channel, jobs and logs."""

import asyncio
import json
import uuid

import pytest
import structlog
from pydantic import SecretStr

from kosh import worker
from kosh.api.live import live as live_socket
from kosh.core import jobs, live
from kosh.core.database import Database
from kosh.core.logs import hide_secrets
from kosh.settings import get_settings


async def test_a_change_that_is_sent_twice_happens_once(restaurant):
    office, key = restaurant.office, uuid.uuid4()
    answers = await asyncio.gather(*(office.ask("POST", "/pairing-code", key=key) for _ in range(3)))
    assert all(answer.json() == answers[0].json() for answer in answers), "the same answer, so the same code"
    assert (await office.ask("POST", "/pairing-code")).text != answers[0].text
    other = await office.ask("PUT", "/pairing-code/app", {"app": "Kitchen"}, key=key)
    assert other.status_code == 409, "the same key for something else"


async def test_a_change_says_what_it_was_about(app, restaurant, database):
    """The app then loads only that again, and skips the live news about its own change."""
    from tests.test_walls import _restaurant_id

    listener, key = app.state.live.join(await _restaurant_id(database, restaurant)), uuid.uuid4()
    first, again = [await restaurant.office.ask("POST", "/pairing-code", key=key) for _ in range(2)]
    assert first.headers["X-Kosh-Changed"] == "devices"
    assert again.headers["X-Kosh-Changed"] == "everything"
    assert (await asyncio.wait_for(listener.news.get(), 2)).command == str(key)
    app.state.live.leave(listener)


async def test_the_check_from_outside_sees_a_database_that_is_gone(restaurant, app):
    ask = restaurant.office.http.get
    assert {(await ask("/connection")).json()[part] for part in ("database", "redis")} == {True}
    before, app.state.database = app.state.database, Database("postgresql+asyncpg://nobody:x@127.0.0.1:1/none")
    assert (await ask("/connection")).json()["database"] is False
    app.state.database = before


async def test_a_change_needs_a_key(restaurant):
    answer = await restaurant.office.http.post("/pairing-code")
    assert (answer.status_code, answer.json()["code"]) == (400, "no-key")


async def test_other_websites_are_refused(restaurant):
    office = restaurant.office
    assert (await office.ask("POST", "/pairing-code", Origin="https://evil.example")).status_code == 403
    assert (await office.ask("POST", "/pairing-code", Origin="http://kosh.test")).status_code == 200
    del office.http.headers["X-Kosh-App"]
    assert (await office.ask("GET", "/setup")).status_code == 400


async def test_cookies_cannot_be_read_or_sent_by_others(browser, restaurant):
    code = (await restaurant.office.do("POST", "/pairing-code"))["code"]
    answer = await browser("counter").ask("POST", "/device/pair", {"code": code, "type": "x"})
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "path=/api" in cookie


async def test_a_change_tells_only_its_own_restaurant(app, restaurant, other_restaurant, database):
    from tests.test_walls import _restaurant_id

    channel = app.state.live
    mine = channel.join(await _restaurant_id(database, restaurant))
    other = channel.join(await _restaurant_id(database, other_restaurant))
    await asyncio.sleep(0.2)
    while not mine.news.empty():
        mine.news.get_nowait()
    while not other.news.empty():
        other.news.get_nowait()
    await restaurant.add_person("Cashier", "1234")
    assert (await asyncio.wait_for(mine.news.get(), 2)).topics == ["session", "setup", "staff"]
    await asyncio.sleep(0.1)
    assert other.news.empty()
    channel.leave(mine)
    channel.leave(other)


async def test_a_ticket_works_once(restaurant):
    ticket = (await restaurant.office.do("POST", "/live/ticket"))["ticket"]
    assert (await live.use_ticket(ticket)).session is not None
    assert await live.use_ticket(ticket) is None


def test_the_worker_tells_the_screens_after_every_job():
    """Each job has an event loop of its own. The second one once used the closed connection of the first."""
    for _ in range(3):
        worker._do(live.tell(uuid.uuid7(), ["bills"], None))


async def test_a_job_runs_once_and_is_tried_again_when_it_fails(database):
    done = []

    @jobs.job("test.work")
    async def work(_, __, details):
        done.append(details["n"])
        if len(done) == 1:
            raise RuntimeError("first time")

    job = uuid.uuid7()
    async with database.transaction() as tx:
        await jobs.save(tx, job, "test.work", {"n": "1"}, None, urgent=False)
    await jobs.do(database, job)
    await jobs.do(database, job)
    assert done == ["1"], "it waits a while before the next try"
    async with database.transaction() as tx:
        await tx.run("update core.jobs set run_at = now() - interval '1 minute' where id = :id", id=job)
        assert job in [row.id for row in await tx.all("select id from core.due_jobs()")]
    await asyncio.gather(jobs.do(database, job), jobs.do(database, job))
    assert done == ["1", "1"]
    async with database.transaction() as tx:
        assert await tx.value("select state from core.jobs where id = :id", id=job) == "done"


def test_logs_hide_secrets():
    event = hide_secrets(
        None, "", {"event": "x", "pin": "1234", "mobile": "9822000101", "path": "/a/98220 00101", "tries": 2}
    )
    assert event == {"event": "x", "pin": "hidden", "mobile": "hidden", "path": "/a/(mobile)", "tries": 2}
    assert json.dumps(event)


async def test_wrong_input_never_repeats_what_was_typed(restaurant):
    with structlog.testing.capture_logs() as logs:
        answer = await restaurant.office.ask(
            "PUT", f"/people/{uuid.uuid4()}", {"name": "", "role": "King", "mobile": "12", "pin": "99"}
        )
    assert answer.status_code == 422
    assert "King" not in answer.text + str(logs)


@pytest.mark.parametrize(
    "change",
    [
        {"KOSH_DATABASE_URL": "postgresql://a:laptop-only-app@x/y"},
        {"KOSH_SAMPLE_DATA_ONLY": "false"},
        {"KOSH_ALLOWED_ORIGINS": ""},
        {"KOSH_SIMULATED_PAYMENTS": "true"},
        {"KOSH_SIMULATED_AI": "true"},
        {"KOSH_SIMULATED_INSTAGRAM": "true"},
        {"KOSH_RAZORPAY_KEY_ID": "rzp_live_1", "KOSH_RAZORPAY_KEY_SECRET": "s"},
    ],
)
def test_unsafe_settings_do_not_start_online(monkeypatch, change):
    from pydantic import ValidationError

    from kosh.settings import Settings

    good = {
        "KOSH_PLACE": "online", "KOSH_DATABASE_URL": "postgresql://a:b@x/y", "KOSH_SECRET_KEY": "s", "KOSH_MESSAGES": "console",
        "KOSH_ALLOWED_ORIGINS": "https://kosh.example", "KOSH_SAMPLE_DATA_ONLY": "true",
    }  # fmt: skip
    monkeypatch.delenv("KOSH_MIGRATE_DATABASE_URL")
    monkeypatch.delenv("KOSH_SIMULATED_PAYMENTS")
    monkeypatch.delenv("KOSH_SIMULATED_AI")
    monkeypatch.delenv("KOSH_SIMULATED_INSTAGRAM")
    monkeypatch.delenv("KOSH_FILES_FOLDER")
    for name, value in good.items():
        monkeypatch.setenv(name, value)
    Settings()
    for name, value in change.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize("page", ["http://kosh.test", "http://tauri.localhost", "https://other.example"])
async def test_the_live_channel_is_only_for_our_own_apps(restaurant, page):
    """It says goodbye in a message: Render's network passes messages on at once, but not the end of a connection."""

    class Socket:
        def __init__(self) -> None:
            self.headers = {"Origin": page}
            self.sent: list[object] = []

        async def accept(self) -> None: ...

        async def receive_text(self) -> str:
            return "not a ticket"

        async def send_text(self, text: str) -> None:
            self.sent.append(json.loads(text))

        async def close(self, code: int) -> None:
            self.sent.append(code)

    socket = Socket()
    await live_socket(socket)
    assert socket.sent[-1] == 4401
    assert (socket.sent[0] == {"topics": [], "end": True}) == (page != "https://other.example")


async def test_the_server_says_how_it_sees_a_visitor(browser, monkeypatch):
    http = browser("office").http
    assert (await http.get("/connection")).json()["way"] == "direct"
    monkeypatch.setattr(get_settings(), "proxy_secret", SecretStr("right"))
    seen = [
        (await http.get("/connection", headers={"X-Kosh-Proxy": secret, "X-Forwarded-For": "1.2.3.4, 5.6.7.8"})).json()
        for secret in ("right", "guess")
    ]
    assert seen[0] == {"way": "proxy", "address": "1.2.3.4", "database": True, "redis": True}
    assert (seen[1]["way"], seen[1]["address"] == "1.2.3.4") == ("wrong secret", False)
