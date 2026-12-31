"""Sales, the dashboard and the reports. The server sends numbers; the app makes the sentences and tables."""

from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, StringConstraints

from kosh.api.bill_shapes import Bill, BillCount, LineShare, PartPayments, PaymentMode, Reason
from kosh.api.shapes import Food, Mobile, Outlet, Paise, Pin, Shape

type SaleStatus = Literal["paid", "part-refund", "refunded", "void"]
ReportText = Annotated[str, StringConstraints(max_length=400)]


# ---------- sales
class SaleRow(Shape):
    id: UUID
    number: str
    place: str
    day: date
    at: int
    customer: str | None
    # In the order in which the money came. Empty if nobody paid.
    modes: list[PaymentMode]
    status: SaleStatus
    total: int


class SalesList(Shape):
    sales: list[SaleRow]
    # Older bills that match, but are not in the list.
    more: int
    bills: int
    amount: int
    staff: list[str]


class MoneyBack(Shape):
    mode: PaymentMode
    amount: int
    state: Literal["waiting", "accepted", "done", "failed"]
    # Kosh cannot send it: a person gives it, from the till or in their own bank app.
    by_hand: bool


class SaleChange(Shape):
    what: Literal["void", "refund"]
    number: str
    amount: int
    reason: str
    by: str
    at: int
    money: list[MoneyBack]


type CheckKind = Literal[
    "changed-twice", "device-removed", "different-sum", "extra-payment", "late", "missing-bill", "not-allowed", "paid-twice",
    "refund-failed", "wrong-clock",
]  # fmt: skip


class CheckDetails(Shape):
    """What else there is to say. Each kind uses some of these."""

    model_config = ConfigDict(extra="ignore")

    # Which part of the bill, such as "dishes" or "printed".
    what: str | None = None
    # What somebody did, by the name of the server's function or of the approval.
    doing: str | None = None
    action: str | None = None
    dish: str | None = None
    # How many minutes a clock was ahead.
    minutes: int | None = None
    # Between which times a missing number was used.
    after: int | None = None
    before: int | None = None


class SaleNote(Shape):
    """Something unusual about this bill, such as that it came after the day was closed."""

    kind: CheckKind
    at: int
    amount: int
    details: CheckDetails


class Sale(Shape):
    bill: Bill
    day: date
    total: int
    status: SaleStatus
    refunded: int
    changes: list[SaleChange]
    # How many of each line were given back already.
    lines_back: list[LineShare]
    # The ways in which money of this bill goes back by hand.
    by_hand: list[PaymentMode]
    notes: list[SaleNote]


class RefundRequest(Shape):
    # None for an amount.
    lines: Annotated[list[LineShare], Field(max_length=300)] | None
    amount: Paise
    reason: Reason


class VoidRequest(Shape):
    reason: Reason
    pin: Pin


class SendSale(Shape):
    mobile: Mobile


# ---------- exports
class ExportBill(Shape):
    number: str
    day: date
    at: int
    place: str
    modes: list[PaymentMode]
    status: SaleStatus
    taxable: int
    cgst: int
    sgst: int
    round_off: int
    total: int
    # In percent.
    rates: list[float]
    # Name, how many, and the price of one.
    dishes: list[tuple[str, int, int]]


class ExportNote(Shape):
    number: str
    bill: str
    day: date
    at: int
    what: Literal["void", "refund"]
    reason: str
    by: str
    amount: int


class DayAmounts(Shape):
    day: date
    taxable: int
    cgst: int
    sgst: int
    round_off: int
    total: int


class ModeAmount(Shape):
    mode: PaymentMode
    bills: int
    amount: int


class SalesExport(Shape):
    bills: list[ExportBill]
    notes: list[ExportNote]
    days: list[DayAmounts]


class Sheet(Shape):
    name: ReportText
    columns: Annotated[list[ReportText], Field(max_length=20)]
    rows: Annotated[list[Annotated[list[ReportText], Field(max_length=20)]], Field(max_length=5000)]


class ExportNews(Shape):
    """What leaves Kosh is written down. With sheets, the answer is a PDF of them."""

    what: Annotated[str, StringConstraints(min_length=1, max_length=60)]
    format: Literal["excel", "pdf", "tally", "gstr-1"]
    from_: Annotated[date, Field(alias="from")]
    to: date
    title: ReportText = ""
    subtitle: ReportText = ""
    sheets: Annotated[list[Sheet], Field(max_length=10)] = Field(default_factory=list)


class Dates(Shape):
    from_: Annotated[date, Field(alias="from")]
    to: date


# ---------- the dashboard
class Totals(Shape):
    sales: int
    bills: int
    guests: int
    discounts: int


class HourSales(Shape):
    # Of the clock, 0 to 23.
    hour: int
    now: int
    before: int


class DaySales(Shape):
    day: date
    sales: int


class DishSales(Shape):
    name: str
    category: str
    food: Food
    quantity: int
    sales: int


class ShortTill(Shape):
    amount: int
    by: str
    reason: str
    day: date


class Cancelling(Shape):
    """Someone cancelled many more cooked dishes in the last 7 days than usual."""

    by: str
    dishes: int
    amount: int
    # How many of them a manager agreed to.
    agreed: int


class Check(Shape):
    id: UUID
    kind: CheckKind
    at: int
    amount: int
    # The bill it is about, if there is one.
    sale: UUID | None
    bill: str
    place: str
    # Who did it, of something that was not allowed.
    by: str
    mode: PaymentMode | None
    till: str
    details: CheckDetails


class PaperBill(Shape):
    total: Annotated[int, Field(gt=0, le=10_000_000_00)]
    day: date
    # Percent.
    gst: Literal[0, 5, 18, 40]


class CheckAnswer(Shape):
    answer: Literal["give-back", "keep", "gave-back", "seen", "was-printed", "never-printed", "look-again"]
    # If a missing bill was printed.
    paper: PaperBill | None = None


class RunningOut(Shape):
    name: str
    at: int


class SupplierDue(Shape):
    amount: int
    pay_by: date


class DashboardFacts(Shape):
    now: Totals
    before: Totals
    # Up to now, against the whole day before.
    hours: list[HourSales]
    days: list[DaySales]
    days_before: list[DaySales]
    dishes: list[DishSales]
    modes: list[ModeAmount]
    busy_tables: int
    short_till: ShortTill | None
    checks: list[Check]
    # For owners, and only after four weeks of bills.
    cancelling: Cancelling | None
    # Both are empty for people who do not manage the stock.
    running_out: list[RunningOut]
    dues: list[SupplierDue]


# ---------- the second half of the first page
class Insight(Shape):
    text: str
    tone: Literal["good", "bad", "neutral"]
    # What the page is called, and its address.
    link: tuple[str, str] | None


class Briefing(Shape):
    """What Kosh's AI noticed. It is written once a day."""

    day: date
    insights: list[Insight]


class BeforeAndNow(Shape):
    # Null if Kosh cannot know.
    now: float | None
    before: float | None


class HowItRuns(Shape):
    # From 0 to 1.
    food_cost: BeforeAndNow
    # Stars, and how many guests gave them.
    rating: BeforeAndNow
    ratings: int
    # From the order to the food, and from asking for the bill until it is paid.
    kitchen_minutes: BeforeAndNow
    paying_minutes: BeforeAndNow
    # Customers that Kosh knows, and those of them who had been here before.
    known_guests: int
    came_back: int


class BusyHour(Shape):
    # Monday is 0.
    weekday: int
    hour: int
    # Usual sales in this hour.
    sales: int


class DishChange(Shape):
    name: str
    now: int
    before: int


class KindSales(Shape):
    kind: Literal["dine-in", "takeaway", "pickup"]
    bills: int
    sales: int


class GivenAway(Shape):
    what: Literal["discount", "refund", "void", "cancelled"]
    times: int
    amount: int


class CaptainSales(Shape):
    name: str
    bills: int
    sales: int
    # Until the first order of a table.
    minutes: int | None


class Owed(Shape):
    customers: int
    amount: int


class DashboardDetails(Shape):
    # Only for owners. Null before the first look.
    briefing: Briefing | None
    # What today will probably bring in altogether. Null without the same weekday in the last weeks.
    expected_today: int | None
    runs: HowItRuns
    # Of the last four weeks.
    busy: list[BusyHour]
    # Dishes that sold much more or much less than before. For one day, the last 7 days count.
    changes: list[DishChange]
    kinds: list[KindSales]
    given_away: list[GivenAway]
    captains: list[CaptainSales]
    owed: Owed | None


class OutletFacts(Shape):
    outlet: Outlet
    now: Totals
    before: Totals
    week_sales: int
    open: bool
    # From 0 to 1. Null without recipes.
    food_cost: float | None


# ---------- reports
class GstOutlet(Shape):
    name: str
    bills: int
    taxable: int
    cgst: int
    sgst: int
    total: int
    rates: list[float]


class CodeSales(Shape):
    code: str
    taxable: int


class PartOfSales(Shape):
    bills: int
    taxable: int


class GstFacts(Shape):
    outlets: list[GstOutlet]
    companies: PartOfSales
    codes: list[CodeSales]
    credit_notes: PartOfSales
    voids: int
    wrong_gstins: int
    missing_numbers: int


class CompanyBill(Shape):
    id: UUID
    number: str
    day: date
    total: int
    gstin: str


class RightGstin(Shape):
    gstin: Annotated[str, Field(pattern=r"^[0-9A-Z]{15}$")]


class GstFile(Shape):
    # Null if the restaurant has only one.
    gstin: str | None
    content: dict[str, Any]


class ZLine(Shape):
    day: date
    # Null while the day is open.
    number: int | None
    by: str
    bills: int
    sales: int
    difference: int
    reason: str


class LateBill(Shape):
    number: str
    till: str
    at: int
    amount: int


class ReportMode(Shape):
    mode: PaymentMode
    amount: int


class DayReport(Shape):
    number: int
    day: date
    closed_by: str
    bills: int
    before_tax: int
    cgst: int
    sgst: int
    rates: list[float]
    round_off: int
    total: int
    modes: list[ReportMode]
    part_payments: PartPayments
    discounts: int
    voids: BillCount
    refunds: BillCount
    cash_difference: int
    # Bills that came after the day was closed. They are not in the numbers above.
    late: list[LateBill]
    # For the captains, by how they came. They are no sales.
    tips: dict[PaymentMode, int]


class CategorySales(Shape):
    name: str
    sales: int


class Leak(Shape):
    what: Literal["void", "refund", "discount", "cancelled"]
    percent: int | None
    at: int
    day: date
    sale: UUID
    number: str
    reason: str
    by: str
    approved_by: str
    amount: int


class PersonSales(Shape):
    id: UUID
    name: str
    role: str
    bills: int
    sales: int
    discounts: int
    # From sitting down to the first order, of captains.
    minutes: int | None


class OutletSales(Shape):
    name: str
    totals: Totals
    best_dish: str
    # From 0 to 1. Null without recipes.
    food_cost: float | None
    # Null without pay, and for those who may not see it.
    staff_cost: float | None


class SoldDish(DishSales):
    # What one plate costs now, from 0 to 1 of its price. Null without a recipe.
    food_cost: float | None


class StockUse(Shape):
    id: UUID
    name: str
    unit: Literal["kg", "litre", "pieces"]
    # Thousandths of the unit: what the recipes say, and what went out in all.
    planned: int
    actual: int
    # Of the difference.
    worth: int


class FoodCostDay(Shape):
    day: date
    # Before GST: all sales, and those of dishes with a recipe.
    sales: int
    covered: int
    cost: int
