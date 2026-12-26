"""Tells open screens what changed. Each API process listens to Redis once and passes news on to its own sockets."""

import asyncio
import contextlib
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from uuid import UUID

import structlog

from kosh.core.redis import RedisProblem, redis
from kosh.core.secrets import digest, new_key
from kosh.settings import get_settings

log = structlog.get_logger("kosh")

TICKET_WORKS_FOR = 30
MOST_WAITING = 100


def _channel() -> str:
    # Laptop and tests may share one Redis.
    return f"kosh:live:{get_settings().place}"


async def tell(restaurant: UUID, topics: Sequence[str], command: UUID | None) -> None:
    """`command` is the change behind this news. The app that made it knows already."""
    news = News(list(topics), str(command) if command else None)
    try:
        await redis().publish(_channel(), json.dumps({"restaurant": str(restaurant), **asdict(news)}))
    except RedisProblem as error:
        log.warning("live news not sent", reason=type(error).__name__)


@dataclass(frozen=True)
class News:
    topics: list[str]
    command: str | None = None


@dataclass(eq=False)
class Listener:
    """One open socket."""

    restaurant: UUID
    news: asyncio.Queue[News] = field(default_factory=lambda: asyncio.Queue(MOST_WAITING))


class LiveChannel:
    def __init__(self) -> None:
        self._listeners: set[Listener] = set()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._listen())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def join(self, restaurant: UUID) -> Listener:
        listener = Listener(restaurant)
        self._listeners.add(listener)
        return listener

    def leave(self, listener: Listener) -> None:
        self._listeners.discard(listener)

    def _pass_on(self, restaurant: str | None, news: News) -> None:
        for listener in self._listeners:
            if restaurant in (None, str(listener.restaurant)):
                # A socket that is this far behind loads everything again anyway.
                with contextlib.suppress(asyncio.QueueFull):
                    listener.news.put_nowait(news)

    async def _listen(self) -> None:
        was_down = False
        while True:
            try:
                async with redis().pubsub() as news:
                    await news.subscribe(_channel())
                    if was_down:
                        self._pass_on(None, News(["everything"]))
                        was_down = False
                    while True:
                        message = await news.get_message(ignore_subscribe_messages=True, timeout=20)
                        if message:
                            content = json.loads(message["data"])
                            self._pass_on(content["restaurant"], News(content["topics"], content["command"]))
            except RedisProblem as error:
                if not was_down:
                    log.warning("live channel waits for Redis", reason=type(error).__name__)
                was_down = True
                await asyncio.sleep(2)


@dataclass
class Ticket:
    """Lets one browser open one socket. Browsers cannot send cookies or headers to the server's own address."""

    restaurant: UUID
    device: UUID | None = None
    session: UUID | None = None
    # A guest's phone. At a table it is a visit, and the channel ends with it.
    visit: UUID | None = None

    @property
    def is_guest(self) -> bool:
        return self.device is None and self.session is None


async def new_ticket(ticket: Ticket) -> str:
    key = new_key()
    content = {name: str(value) for name, value in vars(ticket).items() if value}
    await redis().set(f"kosh:ticket:{digest(key).hex()}", json.dumps(content), ex=TICKET_WORKS_FOR)
    return key


async def use_ticket(key: str) -> Ticket | None:
    text = await redis().getdel(f"kosh:ticket:{digest(key).hex()}")
    if not text:
        return None
    content = {name: UUID(value) for name, value in json.loads(text).items()}
    return Ticket(**content)
