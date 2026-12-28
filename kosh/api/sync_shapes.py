"""What a till sends once it is back, and what it needs to go on alone."""

from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field

from kosh.api.bill_shapes import Action
from kosh.api.shapes import Dish, Paise, Rights, Shape, StaffMember

Proof = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Count = Annotated[int, Field(ge=0, le=1_000_000_000)]
Year = Annotated[str, Field(pattern=r"^\d\d-\d\d$")]


class TillNumber(Shape):
    order: UUID
    year: Year
    number: Annotated[int, Field(gt=0, le=1_000_000_000)]
    text: Annotated[str, Field(min_length=2, max_length=16)]


class TillApproval(Shape):
    """A manager typed their PIN at a till without a connection."""

    id: UUID
    person: UUID
    action: Action
    amount: Paise
    proof: Proof


class Command(Shape):
    """One change. `what` is the name of the server's function, and `where` holds what is usually in its address."""

    id: UUID
    number: Annotated[int, Field(gt=0)]
    at: int
    # The business day that the till counted it for.
    day: date | None = None
    by: UUID
    what: Annotated[str, Field(max_length=60)]
    where: Annotated[dict[str, str | int], Field(max_length=5)] = Field(default_factory=dict)
    body: Any = None
    numbers: Annotated[tuple[TillNumber, ...], Field(max_length=30)] = ()
    approvals: Annotated[tuple[TillApproval, ...], Field(max_length=10)] = ()


class OfflineSignIn(Shape):
    person: UUID
    proof: Proof
    # The window made it, because it could not ask for one.
    key: Annotated[str, Field(min_length=32, max_length=100)]


class SyncWish(Shape):
    # What the device believes the time is.
    now: int
    # The first change that it still has. The server does not wait for older ones.
    oldest: Annotated[int, Field(gt=0)]
    # Read one by one, so that one that cannot be read does not stop the others.
    commands: Annotated[list[dict[str, Any]], Field(max_length=200)]


class SyncResult(Shape):
    now: int
    # The last change of this device that the server has. The device goes on after it.
    last: int
    # Numbers of kitchen tickets, by the ID that the device gave them.
    kots: dict[UUID, int]
    # Changes that the server could not do.
    set_aside: list[UUID]
    # The device was removed. It deletes its data once everything is sent.
    removed: bool


class Heartbeat(Shape):
    now: int
    waiting: Count
    waiting_bills: Count
    # The last bill number of its own that the till used.
    year: Year | None = None
    last_bill: Count = 0


class HeartbeatAnswer(Shape):
    now: int
    last: int
    removed: bool


# ---------- what a device keeps
class CopyPerson(Shape):
    person: StaffMember
    rights: Rights
    # An owner agrees to things, but does not sign in at a till.
    works_here: bool
    # For checking the PIN without a connection. Null until this person has typed it once online.
    salt: str | None
    expected: str | None


class CopyDish(Shape):
    dish: Dish
    hindi: str
    hsn: str
    # Hours, such as 12 to 26. Null: always.
    sold_from: int | None
    sold_to: int | None


class CopySeries(Shape):
    year: Year
    # From this day on.
    starts: date
    # "KP/26-27/A", to which the number is added.
    before: str
    short: str
    last: int


class CopyPrinter(Shape):
    name: str
    prints: Literal["bills", "kots"]
    station: str | None


class CopySeller(Shape):
    """What is on each bill."""

    title: str
    name: str
    legal_name: str
    address: str
    phone: str
    gstin: str
    fssai: str
    place_of_supply: str
    message: str
    upi_id: str
    upi_qr: bool
    paper: str
    hindi: bool
    customer: bool
    kitchen_prices: bool


class CopyRules(Shape):
    rounding: Literal["nearest", "down"]
    service_gst: float
    points_per_rupee: int
    charges_gst: bool


class TillCopy(Shape):
    now: int
    last: int
    zone: str
    # When a new business day begins, in minutes after midnight.
    day_ends: int
    last_closed: date | None
    next_takeaway: int
    people: list[CopyPerson]
    dishes: list[CopyDish]
    # This financial year and the next. Empty for a captain's phone.
    series: list[CopySeries]
    rules: CopyRules
    seller: CopySeller
    printers: list[CopyPrinter]
    # What customers owe, by their ID.
    dues: dict[UUID, int]
