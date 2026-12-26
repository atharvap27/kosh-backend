"""What travels about bills, the kitchen, payments and the day. The names are those of the front end's types.ts."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from kosh.api.shapes import Dish, Line, Mobile, Paise, Pin, PricedOption, Shape, Text

type BillKind = Literal["dine-in", "takeaway", "pickup"]
type PayBy = Literal["upi", "cash", "card"]
type PaymentMode = Literal["upi", "cash", "card", "online", "later"]
type ServeWhen = Literal["now", "with-mains", "after-mains"]
type Action = Literal[
    "discount", "cancel-dish", "lower-bill", "cancel-bill", "over-limit", "unpaid", "open-orders", "without-till", "close-day"
]  # fmt: skip
Quantity = Annotated[int, Field(ge=1, le=999)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
TableName = Annotated[str, StringConstraints(max_length=12)]
Gstin = Annotated[str, Field(pattern=r"^([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z])?$")]


# ---------- customers
class Customer(Shape):
    id: UUID
    mobile: str
    name: str
    visits: int
    last_visit: int | None
    likes: str | None
    group: str | None
    points: int


class CustomerNumber(Shape):
    mobile: Mobile


class NewCustomer(Shape):
    mobile: Mobile
    name: Line


class Due(Shape):
    bill_number: str
    at: int
    amount: int


class ProofShape(Shape):
    """What the cashier typed when no machine confirmed the money."""

    reference: Annotated[str, Field(pattern=r"^(\d{12})?$")] = ""
    card_last4: Annotated[str, Field(pattern=r"^(\d{4})?$")] = ""
    approval_code: Annotated[str, Field(pattern=r"^[0-9A-Za-z]{0,12}$")] = ""


class DuesPayment(Shape):
    mode: PayBy
    amount: Annotated[int, Field(gt=0)]
    proof: ProofShape = ProofShape()


# ---------- bills
class BillLine(Shape):
    id: UUID
    code: int
    name: str
    size: str | None
    add_ons: list[PricedOption]
    note: str
    quantity: int
    unit_price: int
    gst: float
    kitchen: Literal["not-sent", "cooking", "ready", "served"]
    ready_at: int | None


class Discount(Shape):
    kind: Literal["percent", "amount"]
    # Percent, or paise.
    value: Annotated[float, Field(gt=0, le=100_000_000_00)]
    reason: Line


class Payment(Shape):
    mode: PaymentMode
    amount: int
    at: int
    from_: Annotated[str | None, Field(alias="from")]


class NewPart(Shape):
    from_: Annotated[Line | None, Field(alias="from")] = None
    mode: PayBy
    amount: Annotated[int, Field(gt=0)]


class Part(Shape):
    id: UUID
    from_: Annotated[str | None, Field(alias="from")]
    mode: PayBy
    amount: int


class BillRules(Shape):
    rounding: Literal["nearest", "down"]
    service_charge: float
    service_charge_gst: float
    points_per_rupee: int


class Asked(Shape):
    at: int
    by: str | None
    pay_by: PayBy | None


class Held(Shape):
    reason: str
    at: int
    by: str


class Company(Shape):
    gstin: Gstin
    name: Line
    address: Text


class Bill(Shape):
    id: UUID
    number: str
    kind: BillKind
    table_id: str | None
    moved_from: str | None
    token: str | None
    part: str | None
    guests: int
    captain: str | None
    customer: Customer | None
    company: Company | None
    ready_at: int | None
    lines: list[BillLine]
    discount: Discount | None
    points_used: int
    rules: BillRules
    online_charge: int
    opened_at: int
    printed_at: int | None
    asked: Asked | None
    hold: Held | None
    payments: list[Payment]
    parts: list[Part]
    paid_at: int | None
    paid_by: str | None
    # The guests left without paying.
    unpaid: bool


class DishChoice(Shape):
    code: int
    size: Line | None = None
    add_ons: Annotated[tuple[Line, ...], Field(max_length=30)] = ()
    note: Line = ""
    quantity: Quantity = 1


class NewBill(Shape):
    # Made by the app, so that a till can also start bills without a connection.
    id: UUID
    kind: Literal["dine-in", "takeaway"]
    first: DishChoice | None


class NewQuantity(Shape):
    quantity: Annotated[int, Field(ge=0, le=999)]


class DishCancellation(Shape):
    quantity: Quantity
    reason: Reason
    wasted: bool | None = None


class BillCustomer(Shape):
    customer: UUID | None
    use_points: bool = False
    company: Company | None = None


class NewDiscount(Shape):
    discount: Discount | None


class NewServiceCharge(Shape):
    percent: Annotated[int, Field(ge=0, le=100)]


class Place(Shape):
    # Without a table it becomes a takeaway.
    table: TableName | None
    guests: Annotated[int, Field(ge=0, le=500)] = 0


class Seating(Shape):
    id: UUID
    guests: Annotated[int, Field(ge=1, le=500)]
    captain: UUID | None = None
    customer: UUID | None = None


class Because(Shape):
    reason: Reason


class SendingTime(Shape):
    when: ServeWhen = "now"


class LineShare(Shape):
    line_id: UUID
    quantity: Annotated[int, Field(ge=0, le=999)]


class Split(Shape):
    groups: Annotated[list[Annotated[list[LineShare], Field(max_length=300)]], Field(max_length=20)]


class Parts(Shape):
    parts: Annotated[list[NewPart], Field(max_length=50)]


class MoveTo(Shape):
    table: TableName


class MergeInto(Shape):
    bill: UUID


class ReceivedMoney(Shape):
    mode: PaymentMode
    amount: Paise
    part_id: UUID | None = None
    proof: ProofShape = ProofShape()
    # The payment request that this money answers.
    request: UUID | None = None


class SendTo(Shape):
    mobile: Mobile


class Suggestion(Shape):
    dish_name: str
    dishes: list[Dish]


class Stock(Shape):
    in_stock: bool
    back: Literal["today", "one-hour", "by-hand"] = "today"


# ---------- approvals
class ApprovalRequest(Shape):
    person: UUID
    pin: Pin
    action: Action
    # The bill that it is about.
    subject: UUID | None = None
    amount: Paise = 0


class Approved(Shape):
    status: Literal["ok"] = "ok"
    approval: UUID


# ---------- payments and prints
class PaymentWish(Shape):
    bill: UUID
    mode: Literal["upi", "card"]
    amount: Annotated[int, Field(gt=0)]


class PaymentRequest(Shape):
    id: UUID
    upi_link: str
    expires_at: int
    # Nobody but the cashier can see whether the money came.
    is_by_hand: bool


class PaymentState(Shape):
    status: Literal["waiting", "received", "declined", "expired"]


class PrintWish(Shape):
    kind: Literal["bill", "kot", "z-report"]
    bill: UUID | None = None
    # Of the KOT or the Z report.
    number: int | None = None
    printer: Literal["counter", "kitchen"] = "counter"


class Print(Shape):
    id: UUID


# ---------- the kitchen
class KotItem(Shape):
    name: str
    quantity: int


class Kot(Shape):
    number: int
    items: list[KotItem]


class KitchenLine(Shape):
    id: UUID
    code: int
    name: str
    station: str
    quantity: int
    details: str
    ready_at: int | None
    cancelled: bool


class TicketChange(Shape):
    at: int
    by: str
    reason: str


class KitchenTicket(Shape):
    kot: int
    bill_ids: list[UUID]
    kind: BillKind
    place: str
    from_: Annotated[str, Field(alias="from")]
    serve: Literal["with-mains", "after-mains"] | None
    second: bool
    sent_at: int
    promised_at: int | None
    lines: list[KitchenLine]
    change: TicketChange | None
    finished_at: int | None


class KitchenLineRef(Shape):
    kot: int
    line_id: UUID


class KitchenLines(Shape):
    lines: Annotated[list[KitchenLineRef], Field(max_length=500)]


class SeenLines(Shape):
    lines: Annotated[list[UUID], Field(max_length=500)]


class BillLineRef(Shape):
    bill_id: UUID
    line_id: UUID


class BillLines(Shape):
    lines: Annotated[list[BillLineRef], Field(max_length=500)]


class KitchenSummary(Shape):
    done: int
    average_minutes: int


class Shift(Shape):
    started_at: int
    tables: int
    sales: int
    dishes: int
    buzz: bool


class Buzz(Shape):
    buzz: bool


# ---------- the day
class ModeTotal(Shape):
    mode: PaymentMode
    bills: int
    amount: int
    provider_amount: int


class ModeAmounts(Shape):
    upi: int
    cash: int
    card: int
    online: int
    later: int


class PartPayments(Shape):
    on_open_bills: ModeAmounts
    on_earlier_days: ModeAmounts
    old_dues: ModeAmounts


class BillCount(Shape):
    bills: int
    amount: int


class ZReport(Shape):
    number: int
    closed_at: int
    closed_by: str
    bills: int
    before_tax: int
    cgst: int
    sgst: int
    round_off: int
    total: int
    modes: list[ModeTotal]
    part_payments: PartPayments
    discounts: int
    voids: BillCount
    # Money that was given back on bills. Reports from before phase 4 do not have it.
    refunds: BillCount = BillCount(bills=0, amount=0)
    unpaid: BillCount
    cash_difference: int


class PaidOut(Shape):
    label: str
    amount: int


class DrawerShape(Shape):
    opening: int
    received: int
    # Cash that other tills took.
    elsewhere: int
    # Cash refunds. They are in `paid_out` too, but the sales above are already without them.
    given_back: int
    paid_out: PaidOut
    expected: int
    counts: dict[int, int]
    counted: int
    reason: str
    note: str


class OpenDay(Shape):
    date: int
    bills: int
    sales: int
    modes: list[ModeTotal]
    later: int
    part_payments: PartPayments
    unpaid: BillCount
    cash: DrawerShape
    open_orders_approved: bool


class DayState(Shape):
    """One of them. Neither, if this person may not close the day before a manager agreed."""

    open: OpenDay | None = None
    closed: ZReport | None = None


class CashPieces(Shape):
    value: Literal[500, 200, 100, 50, 20, 10, 5, 2, 1]
    pieces: Annotated[int, Field(ge=0, le=9999)]


class CashReason(Shape):
    reason: Reason
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""


class CashOut(Shape):
    amount: Annotated[int, Field(gt=0, le=10_000_000_00)]
    what_for: Reason
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""


class CashHint(Shape):
    text: str
    bill_id: UUID
