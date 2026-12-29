"""Redis passes things on. It never holds the only copy of anything, so Kosh also works while it is empty or down."""

import asyncio
import time
from collections import defaultdict
from weakref import WeakKeyDictionary

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from kosh.core.problems import too_many
from kosh.settings import get_settings

log = structlog.get_logger("kosh")
RedisProblem = (RedisError, OSError)

# One for each event loop: the worker runs every job in a loop of its own, and a connection works only in its loop.
_clients: WeakKeyDictionary[asyncio.AbstractEventLoop, Redis] = WeakKeyDictionary()
# Counts for the time when Redis is down.
_counts: dict[str, int] = defaultdict(int)


def redis() -> Redis:
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None:
        url = get_settings().redis_url.get_secret_value()
        client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=1, health_check_interval=30)
        _clients[loop] = client
    return client


async def close_redis() -> None:
    client = _clients.pop(asyncio.get_running_loop(), None)
    if client is not None:
        await client.aclose()


async def redis_answers() -> bool:
    try:
        return bool(await redis().ping())
    except RedisProblem:
        return False


def _key(name: str, seconds: int) -> str:
    return f"kosh:limit:{name}:{int(time.time()) // seconds}"


async def limit(name: str, most: int, seconds: int, detail: str) -> None:
    """Refuses more than `most` calls with this name in each stretch of `seconds`."""
    key = _key(name, seconds)
    try:
        async with redis().pipeline() as pipe:
            pipe.incr(key)
            pipe.expire(key, seconds)
            count = (await pipe.execute())[0]
    except RedisProblem:
        if len(_counts) > 10_000:
            _counts.clear()
        _counts[key] += 1
        count = _counts[key]
    if count > most:
        raise too_many(detail)


async def not_counted(name: str, seconds: int) -> None:
    """Takes back one call of `limit`, for a try that was right. Counting it first means that nobody can try many at once."""
    key = _key(name, seconds)
    try:
        async with redis().pipeline() as pipe:
            pipe.decr(key)
            pipe.expire(key, seconds)
            await pipe.execute()
    except RedisProblem:
        _counts[key] -= 1
