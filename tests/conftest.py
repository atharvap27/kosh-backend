"""Real PostgreSQL and Redis from compose.yaml. Each test process has its own copy of the database."""

import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

WORKER = os.environ.get("PYTEST_XDIST_WORKER", "gw0")
DATABASE = f"kosh_test_{WORKER}"
SERVER = "127.0.0.1:5433"
ADMIN = f"postgresql://postgres:laptop-only-admin@{SERVER}"
os.environ |= {
    "KOSH_PLACE": "test",
    "KOSH_DATABASE_URL": f"postgresql://kosh_app:laptop-only-app@{SERVER}/{DATABASE}",
    "KOSH_MIGRATE_DATABASE_URL": f"postgresql://kosh_migrate:laptop-only-migrate@{SERVER}/{DATABASE}",
    "KOSH_REDIS_URL": f"redis://127.0.0.1:6380/{1 + int(WORKER.removeprefix('gw'))}",
    "KOSH_SECRET_KEY": "test",
    "KOSH_MESSAGES": "console",
    "KOSH_ALLOWED_ORIGINS": "http://kosh.test",
}

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from sqlalchemy import text  # noqa: E402

from kosh.core import jobs  # noqa: E402
from kosh.core.database import Database, make_engine  # noqa: E402
from kosh.core.redis import redis  # noqa: E402
from kosh.core.roles import make_roles  # noqa: E402
from kosh.demo.load import load  # noqa: E402
from kosh.identity import codes  # noqa: E402
from kosh.main import create_app, running  # noqa: E402
from kosh.settings import get_settings  # noqa: E402


async def as_admin(sql: str, database: str = "postgres") -> None:
    engine = make_engine(f"{ADMIN}/{database}", connections=0)
    async with engine.connect() as connection:
        connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
        await connection.execute(text(sql))
    await engine.dispose()


def migrate() -> None:
    from alembic import command
    from alembic.config import Config

    config = Config("alembic.ini")
    config.attributes["address"] = os.environ["KOSH_MIGRATE_DATABASE_URL"]
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
def database_ready() -> None:
    import asyncio

    async def make() -> None:
        # Test processes that start together must not make the same roles at the same moment.
        engine = make_engine(f"{ADMIN}/postgres", connections=0)
        async with engine.begin() as connection:
            await connection.execute(text("select pg_advisory_xact_lock(1)"))
            await as_admin(f"drop database if exists {DATABASE} with (force)")
            await as_admin(f"create database {DATABASE}")
            await make_roles(
                f"{ADMIN}/{DATABASE}", os.environ["KOSH_DATABASE_URL"], os.environ["KOSH_MIGRATE_DATABASE_URL"]
            )
        await engine.dispose()

    with asyncio.Runner() as runner:
        runner.run(make())
    migrate()
    with asyncio.Runner() as runner:
        runner.run(load(get_settings()))


@pytest.fixture(scope="session")
async def app(database_ready: None) -> AsyncIterator[FastAPI]:
    app = create_app()
    async with running(app):
        yield app


@pytest.fixture
def database(app: FastAPI) -> Database:
    return app.state.database


@pytest.fixture
def admin() -> Callable[[str], Awaitable[None]]:
    """Changes the test database past every rule, such as the clock of a code."""
    return lambda sql: as_admin(sql, DATABASE)


class Phones:
    """Catches messages instead of sending them."""

    def __init__(self) -> None:
        self.codes: dict[str, str] = {}
        self.broken = False

    async def send(self, mobile: str, code: str, minutes: int) -> None:
        if self.broken:
            raise codes.MessageNotSent
        self.codes[mobile] = code


@pytest.fixture(autouse=True)
async def phones(app: FastAPI, database: Database, monkeypatch: pytest.MonkeyPatch) -> Phones:
    """Jobs run at once, without Celery."""
    await redis().flushdb()
    phones = Phones()

    async def do_now(job: uuid.UUID, queue: str) -> None:
        await jobs.do(database, job)

    monkeypatch.setattr(jobs, "hand_over", do_now)
    monkeypatch.setattr(codes, "send_code", phones.send)
    return phones


class Browser:
    """One browser with its own cookies, open in one app."""

    def __init__(self, app: FastAPI, name: str) -> None:
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app, raise_app_exceptions=False),
            base_url="http://kosh.test/api",
            headers={"X-Kosh-App": name},
        )

    async def ask(
        self, method: str, path: str, body: Any = None, *, key: uuid.UUID | None = None, **headers: str
    ) -> httpx.Response:
        if method != "GET":
            headers["Idempotency-Key"] = str(key or uuid.uuid4())
        return await self.http.request(method, path, json=body, headers=headers)

    async def get(self, path: str) -> Any:
        return self._good(await self.ask("GET", path))

    async def do(self, method: str, path: str, body: Any = None) -> Any:
        return self._good(await self.ask(method, path, body))

    def _good(self, answer: httpx.Response) -> Any:
        assert answer.is_success, (answer.status_code, answer.text)
        return answer.json() if answer.content else None

    async def sign_in(self, person: str, pin: str, app: str = "till") -> Any:
        result = await self.do("POST", f"/{app}/session", {"person": person, "pin": pin})
        if result["status"] == "ok":
            self.http.headers["X-Kosh-Session"] = result["key"]
        return result


@pytest.fixture
def browser(app: FastAPI) -> Callable[[str], Browser]:
    return lambda name: Browser(app, name)


class Restaurant:
    """A new restaurant with a signed-in owner."""

    def __init__(self, browser: Callable[[str], Browser], phones: Phones) -> None:
        self.browser = browser
        self.phones = phones
        self.office = browser("office")
        self.mobile = f"9{uuid.uuid4().int % 10**9:09d}"

    async def register(self, name: str = "Test Kitchen") -> None:
        new = {"owner": "Asha Rao", "restaurant": name, "city": "Pune", "mobile": self.mobile}
        assert await self.office.do("POST", "/office/registrations", new) is True
        assert await self.type_code(self.phones.codes[self.mobile]) == {"status": "ok"}

    async def type_code(self, code: str) -> Any:
        return await self.office.do("POST", "/office/session", {"code": code})

    async def add_person(self, role: str, pin: str, name: str = "") -> str:
        person = str(uuid.uuid4())
        await self.office.do("PUT", f"/people/{person}", {"name": name or role, "role": role, "mobile": "", "pin": pin})
        return person

    async def pair(self, app: str = "Counter") -> Browser:
        await self.office.do("POST", "/pairing-code")
        await self.office.do("PUT", "/pairing-code/app", {"app": app})
        code = (await self.office.get("/pairing-code"))["code"]
        device = self.browser("counter" if app == "Counter" else "kitchen")
        assert await device.do("POST", "/device/pair", {"code": code, "type": "Windows"}) == {"status": "ok"}
        return device


@pytest.fixture
async def restaurant(browser: Callable[[str], Browser], phones: Phones) -> Restaurant:
    restaurant = Restaurant(browser, phones)
    await restaurant.register()
    return restaurant


@pytest.fixture
async def other_restaurant(browser: Callable[[str], Browser], phones: Phones) -> Restaurant:
    restaurant = Restaurant(browser, phones)
    await restaurant.register("Other Kitchen")
    return restaurant
