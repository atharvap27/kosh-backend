"""PINs. Five wrong tries lock that person's name for five minutes, on every device."""

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid7

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from sqlalchemy import Row

from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import not_allowed, not_found, refused
from kosh.core.secrets import digest, new_key
from kosh.core.times import now

MOST_TRIES = 5
LOCKED_FOR = timedelta(minutes=5)

_hasher = PasswordHasher(time_cost=2, memory_cost=19_456, parallelism=1)
# Each check takes 19 MB, and the free server is small.
_few_at_once = asyncio.Semaphore(4)


@dataclass
class PinCheck:
    status: Literal["ok", "wrong", "locked"]
    tries_left: int = 0
    locked_until: datetime | None = None


async def hash_pin(pin: str) -> str:
    if not re.fullmatch(r"\d{4,6}", pin):
        raise refused("A PIN has 4 to 6 digits.")
    async with _few_at_once:
        return await asyncio.to_thread(_hasher.hash, pin)


async def _matches(pin: str, pin_hash: str) -> bool:
    async with _few_at_once:
        try:
            return await asyncio.to_thread(_hasher.verify, pin_hash, pin)
        except VerificationError:
            return False


async def check(context: Context, person: UUID, pin: str) -> PinCheck:
    """Counts a wrong try. The caller must save the transaction also when the PIN is wrong."""
    row = await context.tx.one(
        "select p.pin_hash from identity.people p where p.id = :person and p.archived_at is null and (p.title = 'Owner'"
        " or exists (select from identity.person_roles r where r.person_id = p.id and r.outlet_id = :outlet))",
        person=person, outlet=context.outlet,
    )  # fmt: skip
    if row is None or row.pin_hash is None:
        raise not_found("This person")
    # The row is locked from here on, so tries on two devices at once count as two.
    tries = await context.tx.one(
        "insert into identity.pin_tries (person_id, restaurant_id) values (:person, :restaurant)"
        " on conflict (person_id) do update set person_id = excluded.person_id returning wrong, locked_until",
        person=person, restaurant=context.restaurant_id,
    )  # fmt: skip
    if tries is None:
        raise RuntimeError("An insert always returns its row")
    if tries.locked_until and tries.locked_until > now():
        return PinCheck("locked", locked_until=tries.locked_until)
    if await _matches(pin, row.pin_hash):
        await forget_tries(context, person)
        return PinCheck("ok")
    # A finished lock starts the count again.
    wrong = (0 if tries.locked_until else tries.wrong) + 1
    until = now() + LOCKED_FOR if wrong >= MOST_TRIES else None
    await context.tx.run(
        "update identity.pin_tries set wrong = :wrong, locked_until = :until where person_id = :person",
        wrong=wrong, until=until, person=person,
    )  # fmt: skip
    if until:
        await audit.note(context, "pin.locked", subject=person)
        return PinCheck("locked", locked_until=until)
    return PinCheck("wrong", tries_left=MOST_TRIES - wrong)


async def forget_tries(context: Context, person: UUID) -> None:
    await context.tx.run("delete from identity.pin_tries where person_id = :person", person=person)


async def locked_until(context: Context, person: UUID) -> datetime | None:
    until: datetime | None = await context.tx.value(
        "select locked_until from identity.pin_tries where person_id = :person and locked_until > now()", person=person
    )
    return until


async def unlock(context: Context, person: UUID, manager: UUID, pin: str) -> PinCheck:
    """Another manager ends a lock early. Wrong tries count against the manager."""
    title = await context.tx.value("select title from identity.people where id = :id", id=manager)
    if title not in ("Manager", "Owner") or manager == person:
        raise not_allowed()
    result = await check(context, manager, pin)
    if result.status == "ok":
        await forget_tries(context, person)
        context.person = manager
        await audit.note(context, "pin.unlocked", subject=person)
    return result


# ---------- signed in at a device
async def sign_in(context: Context, person: UUID) -> str:
    """Whoever was signed in at this device before is signed out there. The answer is this window's key."""
    await context.tx.run(
        "update identity.sessions set ended_at = now() where device_id = :device and person_id <> :person and ended_at is null",
        device=context.device, person=person,
    )  # fmt: skip
    key = new_key()
    await context.tx.run(
        "insert into identity.sessions (id, restaurant_id, key_hash, person_id, device_id, outlet_id)"
        " values (:id, :restaurant, :key, :person, :device, :outlet)",
        id=uuid7(), restaurant=context.restaurant_id, key=digest(key), person=person, device=context.device,
        outlet=context.outlet,
    )  # fmt: skip
    context.person = person
    return key


async def last_signed_in(context: Context) -> Row[Any] | None:
    """Who is signed in at this device, also if this window is locked."""
    return await context.tx.one(
        "select p.id, p.name, p.title from identity.sessions s join identity.people p on p.id = s.person_id"
        " where s.device_id = :device and s.ended_at is null and p.archived_at is null order by s.created_at desc limit 1",
        device=context.device,
    )


async def signed_in_at(context: Context, session: UUID) -> datetime:
    at: datetime = await context.tx.value("select created_at from identity.sessions where id = :id", id=session)
    return at


async def lock_window(context: Context, session: UUID) -> None:
    await context.tx.run(
        "update identity.sessions set locked_at = now() where id = :id and locked_at is null", id=session
    )


async def choose_workplace(context: Context, session: UUID, workplace: str) -> None:
    await context.tx.run("update identity.sessions set workplace = :place where id = :id", place=workplace, id=session)


async def session_at(context: Context, session: UUID) -> Row[Any] | None:
    return await context.tx.one(
        "select p.id, p.name, p.title, s.workplace from identity.sessions s join identity.people p on p.id = s.person_id where s.id = :id",
        id=session,
    )


async def sessions_of(context: Context, person: UUID) -> Sequence[UUID]:
    rows = await context.tx.all(
        "select id from identity.sessions where person_id = :person and ended_at is null", person=person
    )
    return [row.id for row in rows]
