"""Small steps from database rows to shapes that more than one endpoint needs."""

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from fastapi.responses import Response
from sqlalchemy import Row

from kosh.api.shapes import Dish, Locked, Ok, PairingCode, Rights, StaffMember, WrongTry
from kosh.core.times import milliseconds
from kosh.identity.devices import PairingCode as SavedPairingCode
from kosh.identity.pins import PinCheck

GST_ON_FOOD = {"5": "5%, no input credit", "18": "18%, with input credit", "composition": "Composition scheme"}


def gst_code(text: str) -> str:
    return next(code for code, shown in GST_ON_FOOD.items() if shown == text)


def staff_member(row: Row[Any]) -> StaffMember:
    return StaffMember(id=row.id, name=row.name, role=row.title)


def rights_shape(rights: Mapping[str, bool]) -> Rights:
    """From each right that a person has, and whether it is limited."""
    return Rights(
        bill="bill.make" in rights,
        small_discount="bill.discount" in rights,
        large_discount=rights.get("bill.discount") is False,
        close_day="day.close" in rights,
        void="bill.void" in rights,
        mark_ready="dish.ready" in rights,
        mark_out="dish.out" in rights,
    )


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


def pdf(name: str, content: bytes) -> Response:
    # A name with Hindi or a rupee sign needs the longer way of writing it.
    return Response(
        content,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )
