"""Small steps from database rows to shapes that more than one endpoint needs."""

from typing import Any

from sqlalchemy import Row

from kosh.api.shapes import Dish, Locked, Ok, PairingCode, StaffMember, WrongTry
from kosh.core.times import milliseconds
from kosh.identity.devices import PairingCode as SavedPairingCode
from kosh.identity.pins import PinCheck


def staff_member(row: Row[Any]) -> StaffMember:
    return StaffMember(id=row.id, name=row.name, role=row.title)


def pin_result(check: PinCheck) -> Ok | WrongTry | Locked:
    if check.locked_until:
        return Locked(locked_until=milliseconds(check.locked_until))
    return Ok() if check.status == "ok" else WrongTry(tries_left=check.tries_left)


def pairing_code(saved: SavedPairingCode) -> PairingCode:
    return PairingCode(code=saved.code, expires_at=milliseconds(saved.expires_at), app=saved.app)


def dish(row: Row[Any]) -> Dish:
    return Dish(
        code=row.code, letters=row.letters, name=row.name, category=row.category, gst=row.gst / 100, food=row.food,
        price=row.sizes[0]["price"] if row.sizes else row.price, station=row.station, popular=row.is_popular,
        out_since=milliseconds(row.out_since), out_until=milliseconds(row.out_until), sizes=row.sizes, add_ons=row.add_ons,
    )  # fmt: skip
