"""Paired devices: the owner makes a code in the Back office, and someone types it on the device once."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import not_found
from kosh.core.secrets import digest, letter_code, new_key
from kosh.core.times import now

PAIRING_WORKS_FOR = timedelta(minutes=10)
# A till says every minute that it is there.
SILENT_AFTER = timedelta(minutes=3)
USUAL_NAMES = {"Counter": "Till", "Kitchen": "Kitchen screen", "Captain": "Captain phone"}


class PairingCode(NamedTuple):
    code: str
    expires_at: datetime
    app: str


async def pairing_code(context: Context, outlet: UUID) -> PairingCode | None:
    row = await context.tx.one(
        "select code, expires_at, app from identity.pairing_codes where outlet_id = :outlet", outlet=outlet
    )
    return PairingCode(row.code, row.expires_at, row.app) if row else None


async def new_pairing_code(context: Context, outlet: UUID) -> PairingCode:
    """The code before this one stops working."""
    code, expires_at = letter_code(6), now() + PAIRING_WORKS_FOR
    app: str = await context.tx.value(
        "insert into identity.pairing_codes (outlet_id, restaurant_id, code, app, expires_at)"
        " values (:outlet, :restaurant, :code, 'Counter', :expires)"
        " on conflict (outlet_id) do update set code = excluded.code, expires_at = excluded.expires_at"
        " returning app",
        outlet=outlet, restaurant=context.restaurant_id, code=code, expires=expires_at,
    )  # fmt: skip
    return PairingCode(code, expires_at, app)


async def set_pairing_app(context: Context, outlet: UUID, app: str) -> None:
    await context.tx.run(
        "update identity.pairing_codes set app = :app where outlet_id = :outlet", app=app, outlet=outlet
    )


async def enter_pairing(context: Context, code: str) -> PairingCode | None:
    """Finds the restaurant that made a code, and enters it."""
    row = await context.tx.one("select * from identity.enter_pairing(:code)", code=code)
    if row is None:
        return None
    context.restaurant, context.outlet = row.restaurant_id, row.outlet_id
    return PairingCode(code, row.expires_at, row.app)


async def pair(context: Context, pairing: PairingCode, device_type: str) -> str:
    """Uses up the code. The answer is the key that the device keeps in its cookie."""
    await context.tx.run("delete from identity.pairing_codes where code = :code", code=pairing.code)
    taken = await context.tx.all(
        "select name from identity.devices where outlet_id = :outlet and removed_at is null", outlet=context.outlet
    )
    names, usual = {row.name for row in taken}, USUAL_NAMES[pairing.app]
    name = next(name for number in range(1, len(names) + 2) if (name := f"{usual} {number}") not in names)
    key, context.device = new_key(), uuid7()
    await context.tx.run(
        "insert into identity.devices (id, restaurant_id, outlet_id, app, name, type, key_hash)"
        " values (:id, :restaurant, :outlet, :app, :name, :type, :key)",
        id=context.device, restaurant=context.restaurant_id, outlet=context.outlet, app=pairing.app, name=name,
        type=device_type, key=digest(key),
    )  # fmt: skip
    await audit.note(context, "device.paired", subject=context.device, after={"name": name, "app": pairing.app})
    return key


async def enter(context: Context, key: str, window: str) -> Row[Any] | None:
    """Enters the restaurant of a paired device. `window` is the key of whoever signed in there, or empty."""
    row = await context.tx.one(
        "select * from identity.enter_device(:key, :window)", key=digest(key), window=digest(window) if window else None
    )
    if row:
        context.restaurant, context.outlet = row.restaurant_id, row.outlet_id
        context.device, context.person, context.app = row.device_id, row.person_id, row.app
    return row


async def enter_removed(context: Context, key: str) -> Row[Any] | None:
    """A device that the owner removed while work was waiting on it. It may only send that."""
    row = await context.tx.one("select * from identity.enter_removed_device(:key)", key=digest(key))
    if row:
        context.restaurant, context.outlet, context.device, context.app = (
            row.restaurant_id,
            row.outlet_id,
            row.device_id,
            row.app,
        )
    return row


async def report(context: Context, waiting: int, waiting_bills: int) -> None:
    await context.tx.run(
        "update identity.devices set reported_at = now(), waiting = :waiting, waiting_bills = :bills,"
        " last_seen_at = case when removed_at is null then now() else last_seen_at end,"
        " emptied_at = case when removed_at is not null and :waiting = 0 then now() end where id = :id",
        id=context.device, waiting=waiting, bills=waiting_bills,
    )  # fmt: skip


async def devices_at(context: Context, outlet: UUID) -> Sequence[Row[Any]]:
    return await context.tx.all(
        "select id, name, type, app, last_seen_at, waiting_bills from identity.devices"
        " where outlet_id = :outlet and removed_at is null order by paired_at",
        outlet=outlet,
    )


async def names(context: Context, devices: Sequence[UUID]) -> dict[UUID, str]:
    rows = await context.tx.all("select id, name from identity.devices where id = any(:ids)", ids=list(devices))
    return {row.id: row.name for row in rows}


async def silent(context: Context, tills: Sequence[UUID]) -> dict[UUID, Row[Any]]:
    """Those that the server has not heard for some minutes, and since when. Never the device that asks."""
    rows = await context.tx.all(
        "select id, name, last_seen_at from identity.devices where id = any(:ids) and last_seen_at < :since"
        " and id is distinct from :own",
        ids=list(tills), since=now() - SILENT_AFTER, own=context.device,
    )  # fmt: skip
    return {row.id: row for row in rows}


async def busiest_till(context: Context) -> UUID | None:
    """The till that was seen last. A captain brings cash there."""
    till: UUID | None = await context.tx.value(
        "select id from identity.devices where outlet_id = :outlet and app = 'Counter' and removed_at is null"
        " order by last_seen_at desc limit 1",
        outlet=context.outlet,
    )
    return till


async def still_paired(context: Context, device: UUID) -> bool:
    return bool(
        await context.tx.value("select 1 from identity.devices where id = :id and removed_at is null", id=device)
    )


async def remove(context: Context, device: UUID, outlet: UUID) -> None:
    """Signs the device out at once. A code that is still open must not bring it back."""
    row = await context.tx.one(
        "update identity.devices set removed_at = now() where id = :id and outlet_id = :outlet and removed_at is null"
        " returning name, app",
        id=device, outlet=outlet,
    )  # fmt: skip
    if row is None:
        raise not_found("This device")
    await context.tx.run(
        "update identity.sessions set ended_at = now() where device_id = :id and ended_at is null", id=device
    )
    await context.tx.run("delete from identity.pairing_codes where outlet_id = :outlet", outlet=outlet)
    await audit.note(context, "device.removed", subject=device, before={"name": row.name, "app": row.app})


async def still_works(context: Context, device: UUID) -> bool:
    """Also notes that the device is there. An open live channel asks this now and then."""
    return bool(
        await context.tx.run(
            "update identity.devices set last_seen_at = now() where id = :id and removed_at is null", id=device
        )
    )
