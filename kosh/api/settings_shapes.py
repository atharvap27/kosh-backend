"""Settings in the Back office. The words of the choices are those on the screens."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, SecretStr, StringConstraints

from kosh.api.bill_shapes import Bill
from kosh.api.shapes import (
    ConnectedRazorpay,
    GoogleLink,
    GstOnFood,
    Line,
    Name,
    OptionalGstin,
    OptionalMobile,
    OptionalUpiId,
    Paise,
    Shape,
    Text,
)  # fmt: skip

type Days = Literal["Every day", "Monday to Thursday", "Friday to Sunday", "Monday to Friday", "Saturday and Sunday"]
type PaymentWay = Literal["upi", "cash", "card", "online", "later"]
Time = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]


# ---------- the outlet
class HoursRow(Shape):
    days: Days
    opens: Time
    closes: Time
    # The last pickup order.
    pickup: Time


class OutletChange(Shape):
    name: Name
    phone: Line
    address: Text
    gstin: OptionalGstin
    fssai: Line
    hours: Annotated[list[HoursRow], Field(min_length=1, max_length=2)]
    # Null follows the opening hours.
    day_ends_at: Time | None
    # Null keeps it.
    google_link: GoogleLink | None = None


class OutletSettings(OutletChange):
    google_link: str


class OutletPage(Shape):
    settings: OutletSettings
    tables: int
    areas: int
    # Tables belong to the first outlet in setup.
    is_first: bool
    has_codes: bool
    # The address of its pickup page. Null until the outlet has a name.
    pickup_page: str | None


class NewOutlet(Shape):
    id: UUID
    name: Name


# ---------- the bill
class BillSettings(Shape):
    gst: GstOnFood
    prefix: Annotated[str, Field(pattern=r"^[0-9A-Z/-]{1,9}$")]
    paper: Literal["80 mm", "58 mm"]
    rounding: Literal["Nearest rupee", "Down to a whole rupee"]
    hindi: bool
    upi_qr: bool
    customer: bool
    service_charge: bool
    kitchen_prices: bool
    message: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)]


class BillPage(Shape):
    settings: BillSettings
    restaurant: str
    place: str
    gstin: str
    fssai: str
    upi_id: str
    # The last finished bill, for the picture.
    sample: Bill | None
    # The Hindi name of each dish on it.
    hindi: dict[str, str]


# ---------- printers
class PrinterJob(Shape):
    prints: Literal["bills", "kots"]
    # Only the dishes of this part of the kitchen.
    station: str | None


class NewPrinter(PrinterJob):
    id: UUID
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]
    connection: Annotated[str, StringConstraints(max_length=40)]


class Printers(Shape):
    printers: list[NewPrinter]
    stations: list[str]


# ---------- payments
class PaymentSettings(Shape):
    on: dict[PaymentWay, bool]
    upi_id: OptionalUpiId
    opening_cash: Paise
    # In percent.
    online_charge: Annotated[float, Field(ge=0, le=5)]
    later_limit: Paise
    # In percent.
    discount_limit: Annotated[int, Field(ge=0, le=100)]
    z_report_to: OptionalMobile
    accountant: OptionalMobile


class PaymentPage(Shape):
    settings: PaymentSettings
    has_pin: bool
    # Whether guests can pay online at all: with Razorpay, or only as a trial.
    online: Literal["razorpay", "simulated", "none"]
    # No real money moves.
    is_test: bool
    razorpay: ConnectedRazorpay | None


class RazorpayKeys(Shape):
    key_id: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^rzp_(test|live)_\w{6,40}$")]
    secret: Annotated[SecretStr, Field(min_length=10, max_length=100)]


# ---------- the plan
class Usage(Shape):
    name: str
    used: int
    limit: int


class Plan(Shape):
    name: str
    outlets: int
    price: int
    usage: list[Usage]


class ChosenPlan(Shape):
    name: Line
