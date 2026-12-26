"""What guests order on their own phones. A request waits until the counter accepts it; only then it joins a bill."""

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid7

from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.orders import AddOn, Line

type Source = Literal["table-qr", "website"]
LETTERS: dict[Source, str] = {"table-qr": "QR", "website": "K"}
FIRST_NUMBER: dict[Source, int] = {"table-qr": 1, "website": 1001}
# The app knows these words, so it can show them in the guest's language.
NOBODY_ANSWERED = "Nobody answered"
NOBODY_ANSWERED_LATER = "Nobody answered after opening"


@dataclass
class Request:
    id: UUID
    outlet_id: UUID
    source: Source
    lines: list[Line]
    rounding: Literal["nearest", "down"]
    service_gst: int
    points_for_rupee: int
    total: int
    serial: int = 0
    state: Literal["draft", "waiting", "accepted", "refused", "dropped"] = "waiting"
    table_id: UUID | None = None
    visit_id: UUID | None = None
    guest_key_hash: bytes | None = field(default=None, repr=False)
    customer_name: str = ""
    mobile: str = field(default="", repr=False)
    note: str = ""
    asked_for: datetime | None = None
    online_charge: int = 0
    prepaid: bool = False
    placed_at: datetime | None = None
    answer_by: datetime | None = None
    answered_at: datetime | None = None
    answered_by: UUID | None = None
    order_id: UUID | None = None
    reason: str = ""
    dishes_out: list[int] = field(default_factory=list)

    @property
    def number(self) -> str:
        """ "QR-12" or "K-1040" """
        return f"{LETTERS[self.source]}-{self.serial}"


COLUMNS = [each.name for each in fields(Request)]
# What an answer changes. The dishes and prices of a request stay as they were.
MOVES = ("state", "placed_at", "answer_by", "answered_at", "answered_by", "order_id", "reason", "dishes_out")
KEPT_OF_LINE = ("dish_id", "code", "name", "name_hindi", "size", "note", "quantity", "unit_price", "gst_rate", "hsn", "station")  # fmt: skip


async def forget(context: Context, mobile: str) -> None:
    """The customer was removed. Orders that still wait for an answer keep their name."""
    await context.tx.run(
        "update orders.order_requests set mobile = '', customer_name = '' where mobile = :mobile and state <> 'waiting'",
        mobile=mobile,
    )


# ---------- loading and saving
async def _load(context: Context, where: str, *, lock: bool = False, **values: object) -> list[Request]:
    rows = await context.tx.all(
        f"select {', '.join(COLUMNS)} from orders.order_requests where {where}{' for update' if lock else ''}",  # noqa: S608
        **values,
    )
    return [Request(**{**row._asdict(), "lines": [_line(each) for each in row.lines]}) for row in rows]


def _line(saved: dict[str, Any]) -> Line:
    content: dict[str, Any] = {name: saved[name] for name in KEPT_OF_LINE} | {"dish_id": UUID(saved["dish_id"])}
    return Line(id=UUID(saved["id"]), add_ons=tuple(AddOn(**each) for each in saved["add_ons"]), **content)


def _saved(line: Line) -> dict[str, object]:
    kept = {name: getattr(line, name) for name in KEPT_OF_LINE}
    return kept | {"id": str(line.id), "dish_id": str(line.dish_id), "add_ons": [asdict(each) for each in line.add_ons]}


async def add(context: Context, request: Request) -> Request:
    """Gives it the next number of its kind. Numbers never start again, so a guest always finds their own order."""
    await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 8))", id=str(request.outlet_id))
    last = await context.tx.value(
        "select max(serial) from orders.order_requests where outlet_id = :outlet and source = :source",
        outlet=request.outlet_id, source=request.source,
    )  # fmt: skip
    request.serial = last + 1 if last else FIRST_NUMBER[request.source]
    names = [*COLUMNS, "restaurant_id"]
    values = ", ".join("cast(:lines as jsonb)" if name == "lines" else f":{name}" for name in names)
    await context.tx.run(
        f"insert into orders.order_requests ({', '.join(names)}) values ({values})",  # noqa: S608
        **{name: getattr(request, name) for name in COLUMNS if name != "lines"},
        lines=json.dumps([_saved(line) for line in request.lines]),
        restaurant_id=context.restaurant_id,
    )
    context.changed("orders")
    return request


async def save(context: Context, request: Request) -> None:
    changes = ", ".join(f"{name} = :{name}" for name in MOVES)
    await context.tx.run(
        f"update orders.order_requests set {changes} where id = :id",  # noqa: S608
        id=request.id, **{name: getattr(request, name) for name in MOVES},
    )  # fmt: skip
    context.changed("orders")


# ---------- finding
def _parsed(number: str) -> tuple[Source, int]:
    letters, _, serial = number.partition("-")
    source = next((source for source, each in LETTERS.items() if each == letters), None)
    if source is None or not serial.isdecimal() or len(serial) > 9:
        raise not_found("This order")
    return source, int(serial)


async def waiting(context: Context, outlet: UUID) -> list[Request]:
    """Newest first."""
    return await _load(
        context, "outlet_id = :outlet and state = 'waiting' order by placed_at desc, serial desc", outlet=outlet
    )


async def waiting_at(context: Context, table: UUID) -> list[Request]:
    """Newest first."""
    return await _load(
        context, "table_id = :table and state = 'waiting' order by placed_at desc, serial desc", table=table
    )


async def of_visit(context: Context, visit: UUID) -> list[Request]:
    """Oldest first. Without refused ones that the guest has read."""
    return await _load(context, "visit_id = :visit and seen_at is null order by serial", visit=visit)


async def of_phone(context: Context, phone: bytes) -> list[Request]:
    """Orders for pickup from one phone, newest first."""
    return await _load(
        context,
        "guest_key_hash = :phone and seen_at is null and state not in ('draft', 'dropped') order by serial desc limit 20",
        phone=phone,
    )


async def by_phone(context: Context, phone: bytes, number: str, *, lock: bool = False) -> Request | None:
    """Only the phone that ordered finds it."""
    source, serial = _parsed(number)
    found = await _load(
        context, "guest_key_hash = :phone and source = :source and serial = :serial", lock=lock,
        phone=phone, source=source, serial=serial,
    )  # fmt: skip
    return found[0] if found else None


async def is_from(context: Context, request_id: UUID, phone: bytes) -> bool:
    return bool(await _load(context, "id = :id and guest_key_hash = :phone", id=request_id, phone=phone))


async def drafts_of(context: Context, phone: bytes) -> list[Request]:
    return await _load(
        context, "guest_key_hash = :phone and state = 'draft' order by serial desc", lock=True, phone=phone
    )


async def accepted_for(context: Context, orders: Sequence[UUID]) -> list[Request]:
    """Oldest first."""
    return await _load(
        context, "order_id = any(:ids) and state = 'accepted' order by answered_at, serial", ids=list(orders)
    )


async def lock_by_id(context: Context, request_id: UUID) -> Request:
    found = await _load(context, "id = :id", lock=True, id=request_id)
    if not found:
        raise not_found("This order")
    return found[0]


async def lock_waiting(context: Context, number: str) -> Request:
    """For an answer. Of two people who answer at once, the second reads that it was answered."""
    source, serial = _parsed(number)
    found = await _load(
        context, "outlet_id = :outlet and source = :source and serial = :serial", lock=True,
        outlet=context.outlet, source=source, serial=serial,
    )  # fmt: skip
    if not found:
        raise not_found("This order")
    if found[0].state != "waiting":
        raise refused(f"Order {number} is no longer waiting. Someone has answered it.")
    return found[0]


async def lock_last_accepted(context: Context, since: datetime) -> Request | None:
    """What this person accepted last."""
    found = await _load(
        context,
        "outlet_id = :outlet and state = 'accepted' and answered_by = :person and answered_at >= :since"
        " order by answered_at desc limit 1",
        lock=True, outlet=context.outlet, person=context.person, since=since,
    )  # fmt: skip
    return found[0] if found else None


async def note_seen(context: Context, number: str) -> None:
    """The guest has read that this order was refused."""
    source, serial = _parsed(number)
    await context.tx.run(
        "update orders.order_requests set seen_at = now() where outlet_id = :outlet and source = :source and serial = :serial"
        " and state = 'refused' and (visit_id = :visit or guest_key_hash = :phone)",
        outlet=context.outlet, source=source, serial=serial, visit=context.visit, phone=context.phone,
    )  # fmt: skip
    context.changed("orders")


async def follow(context: Context, old: UUID, new: UUID) -> None:
    """The guests sat down at another table before the counter answered."""
    await context.tx.run(
        "update orders.order_requests set table_id = :new where table_id = :old and state = 'waiting'", old=old, new=new
    )
    context.changed("orders")


async def count_waiting(context: Context, phone: bytes, mobile: str) -> int:
    """Of this phone, or for this mobile number."""
    count: int = await context.tx.value(
        "select count(*) from orders.order_requests where outlet_id = :outlet and state = 'waiting'"
        " and (mobile = :mobile or guest_key_hash = :phone)",
        outlet=context.outlet, mobile=mobile, phone=phone,
    )  # fmt: skip
    return count


# ---------- changing
def new_id() -> UUID:
    return uuid7()


def answer(context: Context, request: Request, state: Literal["accepted", "refused"], at: datetime) -> None:
    request.state, request.answered_at, request.answered_by = state, at, context.person
