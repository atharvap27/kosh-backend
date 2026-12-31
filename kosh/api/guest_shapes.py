"""What travels about guests who order on their own phones. The names are those of the front end's types.ts."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from kosh.api.bill_shapes import Bill, BillLine, BillRules, DishChoice, Kot, PayBy, Reason, Tip
from kosh.api.shapes import Dish, Mobile, Name, Shape
from kosh.customers.feedback import HideReason
from kosh.customers.feedback import Reason as WentWrong

type WaiterNeed = Literal["water", "cutlery", "clean", "other"]
# Milliseconds, until the year 2100.
Moment = Annotated[int, Field(ge=0, le=4_102_444_800_000)]
OrderNote = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
Dishes = Annotated[list[DishChoice], Field(min_length=1, max_length=50)]


# ---------- the restaurant and its menu
class GuestDish(Dish):
    hindi: str
    description: str
    description_hindi: str
    photo: str | None
    goes_with: list[int]


class Category(Shape):
    name: str
    hindi: str


class GuestMenu(Shape):
    dishes: list[GuestDish]
    categories: list[Category]


class PickupHours(Shape):
    open: bool
    from_: Annotated[int, Field(alias="from")]
    until: int
    times: list[int]


class Average(Shape):
    guests: int
    stars: float


class GuestRestaurant(Shape):
    name: str
    outlet: str
    outlet_hindi: str
    address: str
    phone: str
    open: bool
    opens_at: int
    closes_at: int
    paused: bool
    # Whether guests get messages about their order. Until Kosh sends them, no screen may promise one.
    sends_updates: bool = False
    pay_online: bool
    online_charge: float
    ways: list[PayBy]
    rules: BillRules
    pickup: PickupHours
    # What guests said in public. Null until the first of them.
    rating: Average | None
    # Where guests can write a review. Null without one.
    google_link: str | None


# ---------- orders
class OnlineOrder(Shape):
    id: str
    source: Literal["table-qr", "website"]
    table_id: str | None
    customer_name: str | None
    mobile: str | None
    lines: list[BillLine]
    note: str | None
    asked_for: int | None
    prepaid: bool
    rules: BillRules
    online_charge: int
    placed_at: int


class Yes(Shape):
    accepted: Literal[True] = True
    at: int
    bill_id: UUID


class No(Shape):
    accepted: Literal[False] = False
    at: int
    reason: str
    out: list[int]
    refund_number: str | None


class GuestOrder(Shape):
    order: OnlineOrder
    answer: Yes | No | None
    bill: Bill | None
    # Whether the guest rated it.
    rated: bool


class WaiterCall(Shape):
    id: UUID
    table_id: str
    need: WaiterNeed
    at: int


# ---------- at a table
class ScannedCode(Shape):
    code: Annotated[str, Field(min_length=1, max_length=100)]


class Scanned(Shape):
    visit: UUID


class TableVisit(Shape):
    table: str
    waiter: str | None
    bills: list[Bill]
    waiting: list[OnlineOrder]
    refused: GuestOrder | None
    call: WaiterCall | None
    placed_at: int | None
    accepted_at: int | None
    paid: Bill | None
    # Whether someone at the table rated that bill.
    rated: bool


class TableOrder(Shape):
    dishes: Dishes
    note: OrderNote = ""


class BillWish(Shape):
    pay_by: PayBy
    # Only if the guest chose one.
    tip: Tip = 0


class Need(Shape):
    need: WaiterNeed


class Rating(Shape):
    stars: Annotated[int, Field(ge=1, le=5)]
    # What went wrong. It only counts with fewer than 4 stars.
    reasons: Annotated[tuple[WentWrong, ...], Field(max_length=6)] = ()
    words: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    # The phone told the guest that everyone can read it.
    is_public: bool = False
    shows_name: bool = False


class Review(Shape):
    stars: int
    reasons: list[WentWrong]
    words: str
    # Why the restaurant hid the words.
    hidden: HideReason | None
    name: str | None
    day: date


class Reviews(Average):
    # The newest first.
    reviews: list[Review]


# ---------- pickup
class PickupWish(Shape):
    dishes: Dishes
    note: OrderNote = ""
    name: Name
    mobile: Mobile
    asked_for: Moment


class Checkout(Shape):
    """What Razorpay Checkout needs. Only the key ID may reach a browser."""

    key: str
    order_id: str
    amount: int
    currency: Literal["INR"] = "INR"
    name: str


class GuestPayment(Shape):
    id: UUID
    upi_link: str
    expires_at: int
    # The restaurant has only a UPI ID, so a waiter has to look whether the money came.
    is_by_hand: bool
    checkout: Checkout | None


class CheckoutResult(Shape):
    payment: Annotated[str, Field(max_length=100)]
    signature: Annotated[str, Field(max_length=200)]


# ---------- at the counter
class Incoming(Shape):
    orders: list[OnlineOrder]
    paused: bool


class PickupTimes(Shape):
    choices: list[int]
    suggested: int
    open_tickets: int
    mains_minutes: int
    sends_updates: bool = False


class Acceptance(Shape):
    ready_at: Moment | None


class Accepted(Shape):
    bill_id: UUID
    kot: Kot | None


class Rejection(Shape):
    reason: Reason
    out: Annotated[tuple[int, ...], Field(max_length=50)] = ()


class Paused(Shape):
    paused: bool
