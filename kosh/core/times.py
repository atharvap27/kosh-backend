"""Times are UTC in the database and milliseconds since 1970 in the API."""

from datetime import UTC, datetime
from typing import overload


def now() -> datetime:
    return datetime.now(UTC)


@overload
def milliseconds(at: datetime) -> int: ...
@overload
def milliseconds(at: None) -> None: ...
def milliseconds(at: datetime | None) -> int | None:
    return None if at is None else round(at.timestamp() * 1000)


def from_milliseconds(at: int) -> datetime:
    return datetime.fromtimestamp(at / 1000, UTC)
