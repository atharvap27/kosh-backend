"""Redis passes things on. It never holds the only copy of anything, so Kosh also works while it is empty or down."""

import time
from collections import defaultdict

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from kosh.core.problems import too_many
from kosh.settings import get_settings

log = structlog.get_logger("kosh")
RedisProblem = (RedisError, OSError)

_client: Redis | None = None
# Counts for the time when Redis is down.
_counts: dict[str, int] = defaultdict(int)


def redis() -> Redis:
    global _client
    if _client is None:
        url = get_settings().redis_url.get_secret_value()
        _client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=1, health_check_interval=30)
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


async def redis_answers() -> bool:
    try:
        return bool(await redis().ping())
    except RedisProblem:
        return False


async def limit(name: str, most: int, seconds: int, detail: str) -> None:
    """Refuses more than `most` calls with this name in each stretch of `seconds`."""
    stretch = int(time.time()) // seconds
    key = f"kosh:limit:{name}:{stretch}"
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
