"""What travels between the apps and the server. The names are those of the front end's types.ts."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel


class Shape(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, validate_by_name=True, validate_by_alias=True, extra="forbid")


def _tidy_mobile(value: object) -> object:
    if not isinstance(value, str):
        return value
    digits = "".join(each for each in value if each.isdigit())
    return digits[2:] if len(digits) == 12 and digits.startswith("91") else digits


Mobile = Annotated[str, BeforeValidator(_tidy_mobile), Field(pattern=r"^[6-9]\d{9}$")]
OptionalMobile = Annotated[str, BeforeValidator(_tidy_mobile), Field(pattern=r"^([6-9]\d{9})?$")]
Line = Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
Pin = Annotated[str, Field(pattern=r"^\d{4,6}$")]
Paise = Annotated[int, Field(ge=0, le=100_000_000_00)]

OptionalGstin = Annotated[str, Field(pattern=r"^([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z])?$")]
OptionalUpiId = Annotated[str, Field(pattern=r"^([\w.-]{2,}@[A-Za-z][A-Za-z0-9]+)?$", max_length=80)]
# Guests are sent there, so it must be a page of Google.
GoogleLink = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=500),
    Field(pattern=r"^(https://(g\.page|(maps\.app\.)?goo\.gl|([a-z-]+\.)?google\.(com|co\.in))/\S+)?$"),
]
type GstOnFood = Literal["5%, no input credit", "18%, with input credit", "Composition scheme"]

IFSC = r"^[A-Z]{4}0[A-Z0-9]{6}$"
IFSC_OR_NOTHING = r"^([A-Z]{4}0[A-Z0-9]{6})?$"
type Food = Literal["veg", "non-veg", "egg"]
type SetupStep = Literal["restaurant", "menu", "tables", "devices", "staff", "payments"]
type PairingApp = Literal["Counter", "Kitchen", "Captain"]
type Workplace = Literal["display", "captain"]


# ---------- signing in
class Owner(Shape):
    name: str
    mobile: str
    restaurant: str
    outlet: str
    steps_left: list[SetupStep]
    role: Literal["Owner", "Manager"]
    # Such as "sales.see". The owner has all of them.
    rights: list[str]


class MobileNumber(Shape):
    mobile: Mobile


class Registration(Shape):
    owner: Name
    restaurant: Name
    city: Name
    mobile: Mobile


class SentCode(Shape):
    mobile: str
    resend_at: int
    # No message was sent: the code is only in the server's log.
    is_stand_in: bool


class TypedCode(Shape):
    code: Annotated[str, Field(pattern=r"^\d{6}$")]


class Ok(Shape):
    status: Literal["ok"] = "ok"


class WrongTry(Shape):
    status: Literal["wrong"] = "wrong"
    tries_left: int


class Expired(Shape):
    status: Literal["expired"] = "expired"


class Locked(Shape):
    status: Literal["locked"] = "locked"
    locked_until: int


type CodeResult = Ok | WrongTry | Expired
type PinResult = Ok | WrongTry | Locked


# ---------- devices
class PairedDevice(Shape):
    id: UUID
    name: str


class PairRequest(Shape):
    code: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, max_length=12)]
    type: Line


class Wrong(Shape):
    status: Literal["wrong"] = "wrong"


class OtherApp(Shape):
    status: Literal["other-app"] = "other-app"
    app: PairingApp


type PairResult = Ok | Wrong | Expired | OtherApp


class PairingCode(Shape):
    code: str
    expires_at: int
    app: str


class PairingFor(Shape):
    app: PairingApp


class OfficeDevice(Shape):
    id: UUID
    name: str
    type: str
    app: PairingApp
    last_seen: int
    online: bool
    # Bills that were still waiting on it when the server heard it last.
    waiting_bills: int


# ---------- the till and the kitchen
class Till(Shape):
    restaurant: str
    outlet: str
    name: str
    city: str
    gstin: str


class StaffMember(Shape):
    id: UUID
    name: str
    # Such as "Captain". An owner is no one's staff, but may agree to something at the till.
    role: str


class PinTry(Shape):
    person: UUID
    pin: Pin


class ManagerPin(Shape):
    manager: UUID
    pin: Pin


class Session(Shape):
    staff: StaffMember
    open_bills: int


class SignedIn(Shape):
    """`key` belongs to this window. It is useless without the cookie of the device."""

    status: Literal["ok"] = "ok"
    session: Session
    key: str


type SignInResult = SignedIn | WrongTry | Locked


class TillState(Shape):
    status: Literal["signed-out", "signed-in", "locked"]
    session: Session | None


class KitchenSession(Shape):
    staff: StaffMember
    workplace: Workplace | None


class ChosenWorkplace(Shape):
    workplace: Workplace


class Points(Shape):
    paise_for_point: int
    per_rupee: int
    # Points can be used from this many on.
    least: int


class CounterSettings(Shape):
    ways: list[Literal["upi", "cash", "card"]]
    later_limit: int | None
    discount_limit: int
    service_charge: int
    sends_z_report: bool
    # Null if this restaurant gives no points.
    points: Points | None


class Rights(Shape):
    model_config = ConfigDict(alias_generator=lambda name: name.replace("_", "-"), validate_by_name=True)

    bill: bool
    small_discount: bool
    large_discount: bool
    close_day: bool
    void: bool
    mark_ready: bool
    mark_out: bool


class PricedOption(Shape):
    name: str
    price: int
    hindi: str


class Dish(Shape):
    code: int
    letters: str
    name: str
    category: str
    price: int
    gst: float
    food: Food
    station: str
    popular: bool
    out_since: int | None
    out_until: int | None
    sizes: list[PricedOption]
    add_ons: list[PricedOption]


class Table(Shape):
    id: str
    area: str
    seats: int


# ---------- setting up
class RestaurantDetails(Shape):
    name: Name
    outlet: Line
    gstin: OptionalGstin
    no_gstin: bool
    fssai: Line
    address: Text
    gst_on_food: GstOnFood
    phone: Line


class SetupDish(Shape):
    id: UUID
    name: Name
    category: Name
    price: int | None
    food: Food


class NewDish(Shape):
    id: UUID
    name: Name
    category: Name
    price: Paise
    food: Food


class SetupArea(Shape):
    id: UUID
    name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)]
    letter: Annotated[str, Field(pattern=r"^[A-Z]{0,2}$")]
    tables: Annotated[int, Field(ge=0, le=200)]
    # How many people fit at table 1, 2 and so on.
    seats: Annotated[list[Annotated[int, Field(ge=1, le=100)]], Field(max_length=200)] = []


class SetupDevice(Shape):
    id: UUID
    name: str
    detail: str
    kind: Literal["screen", "printer"]
    status: Literal["connected", "searching", "not-found"]


class SetupPerson(Shape):
    id: UUID
    name: str
    role: str
    mobile: str


class SalaryAccount(Shape):
    """Where the pay goes. Kosh does not move the money."""

    way: Literal["bank", "upi", "cash"]
    account: Annotated[str, Field(pattern=r"^(\d{9,18})?$")] = ""
    ifsc: Annotated[str, Field(pattern=IFSC_OR_NOTHING)] = ""
    upi_id: OptionalUpiId = ""


class PersonChange(Shape):
    name: Name
    # One of the usual ones, or a role that the owner added.
    role: Name
    mobile: OptionalMobile
    pin: Pin | None
    # Null keeps the outlet. A new person starts at the first one.
    outlet: UUID | None = None
    # Null keeps what was entered before.
    monthly_pay: Paise | None = None
    overtime_pay: Paise | None = None
    # Null keeps it. A new person joins today.
    joined_on: date | None = None
    # Null keeps it.
    salary: SalaryAccount | None = None


class ConnectedRazorpay(Shape):
    """The restaurant's own account. Its secret never leaves the server."""

    key_id: str
    connected_at: int


class SetupPayments(Shape):
    upi_id: OptionalUpiId
    google_link: GoogleLink


class SavedSetupPayments(SetupPayments):
    razorpay: ConnectedRazorpay | None


class Setup(Shape):
    city: str
    done: list[SetupStep]
    details: RestaurantDetails
    dishes: list[SetupDish]
    areas: list[SetupArea]
    devices: list[SetupDevice]
    staff: list[SetupPerson]
    payments: SavedSetupPayments


type Mark = Literal["present", "half", "leave", "absent", "off"]


class TodayAtWork(Shape):
    # Null if nobody marked it yet.
    mark: Mark | None
    # The first sign-in at a till or a phone.
    since: int | None


class Person(SetupPerson):
    outlet: UUID
    joined_on: date
    # Only for managers, and only if the owner lets them in.
    opens_office: bool
    # Null if nobody entered it, or if it is not for the one who asks.
    monthly_pay: int | None
    overtime_pay: int | None
    today: TodayAtWork


class OfficeAccess(Shape):
    allowed: bool


class OwnPin(Shape):
    pin: Pin


class NewPin(Shape):
    old: Pin
    new: Pin


class Activity(Shape):
    id: UUID
    at: int
    who: str
    what: str
    agreed_by: str
    agreed_offline: bool
    # Such as "Till 1" or "Back office".
    place: str


class ActivityPerson(Shape):
    id: UUID
    name: str


class ActivityPage(Shape):
    lines: list[Activity]
    # Whose lines the owner can choose, also of people who left.
    people: list[ActivityPerson]
    # Whether there are older ones.
    more: bool


class QrCodeRequest(Shape):
    make_new: bool = False


class TableCode(Shape):
    table: str
    link: str


# ---------- the Back office
class Outlet(Shape):
    id: UUID
    name: str


class Outlets(Shape):
    current: Outlet
    all: list[Outlet]
    # Whether this outlet never had a bill.
    is_new: bool
    # When a business day ends, such as "05:00".
    day_ends_at: str


class ChosenOutlet(Shape):
    id: UUID


class SectionCounts(Shape):
    dishes: int
    dishes_out: int
    staff: int
    customers: int
    # Items that need an order now. Null for people who do not manage the stock.
    running_out: int | None
    # How many came to work today.
    working: int
    scheduled_posts: int
    # Suggestions that wait. Null for managers.
    ideas: int | None


class Permission(Shape):
    name: str
    allowed: list[bool]


class Roles(Shape):
    names: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]]
    permissions: list[Permission]


# ---------- the live channel
class LiveTicket(Shape):
    ticket: str
    # Empty means the address that the app is open at.
    url: str
