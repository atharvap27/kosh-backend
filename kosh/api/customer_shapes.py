"""Customers in the Back office."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from kosh.api.bill_shapes import Due
from kosh.api.shapes import Mobile, Name, Shape, Text
from kosh.customers.feedback import HideReason
from kosh.customers.feedback import Reason as WentWrong

type Group = Literal["Regular", "New", "Not seen lately"]
# What comes first in the list.
type Order = Literal["last", "spent", "visits", "average", "points"]
type ContactField = Literal["Name", "Mobile", "Birthday", "Notes for staff", "Do not use"]
# "14 January"
Birthday = Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)]


class CustomerRow(Shape):
    id: UUID
    mobile: str
    name: str
    visits: int
    spent: int
    average_bill: int
    last_visit: date | None
    since: date
    likes: str | None
    group: Group | None
    agreed: bool
    points: int
    note: str
    birthday: str | None


class Guest(Shape):
    id: UUID
    name: str
    visits: int
    amount: int


class CustomerOverview(Shape):
    """How the restaurant does with the guests it knows."""

    known: int
    came_this_month: int
    # Of those who came this month, how many had been here before.
    came_back: int
    new_this_month: int
    # Points that nobody used yet, and what they are worth.
    points: int
    points_worth: int
    # What they spent in all, and how often they came.
    top_spenders: list[Guest]
    most_visits: list[Guest]
    # Guests who are missing by their own habit, those of them who agreed to messages, and what they spent in a usual month.
    missing: int
    missing_agreed: int
    missing_a_month: int
    # Messages that wait for the owner.
    messages_waiting: int


class Invitation(Shape):
    """What Kosh wrote to a guest who stopped coming."""

    id: UUID
    customer: UUID
    name: str
    mobile: str
    visits: int
    reason: str
    percent: int | None
    message: str
    state: Literal["waiting", "sent"]
    sent_on: date | None
    # The day of the next bill, within 30 days, and what they spent in that time.
    came_back: date | None
    spent: int


class Invitations(Shape):
    invitations: list[Invitation]
    is_writing: bool
    problem: str | None
    missing: int
    missing_agreed: int


class InvitationText(Shape):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class Owing(Shape):
    id: UUID
    name: str
    mobile: str
    amount: int
    # Bills that are not paid yet, and the day of the oldest one.
    bills: int
    since: date
    last_paid: date | None


class DuesMonth(Shape):
    # Its first day.
    month: date
    added: int
    received: int
    # At the end of the month, or now.
    owed: int


class PayLater(Shape):
    owing: list[Owing]
    # The newest first.
    months: list[DuesMonth]
    # Whether customers can pay later here, and up to how much.
    limit: int | None


class MoneyReceived(Shape):
    way: Literal["upi", "cash", "card"]
    amount: Annotated[int, Field(gt=0, le=100_000_000)]
    reference: Annotated[str, Field(pattern=r"^([0-9]{12})?$")] = ""


class GroupCounts(Shape):
    all: int
    regular: int
    away: int
    new: int


class CustomerList(Shape):
    # Those who came last first, at most 500.
    people: list[CustomerRow]
    more: int
    counts: GroupCounts
    owing: list[Owing]


class Visit(Shape):
    # Null while the bill is open.
    day: date | None
    place: str
    # The dearest first.
    dishes: list[str]
    amount: int | None


class Favourite(Shape):
    dish: str
    times: int


class CustomerProfile(CustomerRow):
    dues: list[Due]
    history: list[Visit]
    favourites: list[Favourite]


class NewCustomerDetails(Shape):
    id: UUID
    mobile: Mobile
    name: Name
    birthday: Birthday | None
    note: Text
    agreed: bool


class CustomerDetails(Shape):
    name: Name
    birthday: Birthday | None
    note: Text


class CustomerNote(Shape):
    note: Text


class Consent(Shape):
    agreed: bool


class CustomerMessage(Shape):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=1000)]


# ---------- groups
class NumberRule(Shape):
    kind: Literal["visits", "away", "average"]
    value: Annotated[int, Field(ge=1, le=1_000_000)]


class DishRule(Shape):
    kind: Literal["likes"]
    dish: Annotated[str, StringConstraints(min_length=1, max_length=80)]


GroupRule = Annotated[NumberRule | DishRule, Field(discriminator="kind")]


class CustomerGroup(Shape):
    id: str
    name: str
    # Null for the groups that Kosh always has.
    rule: GroupRule | None
    people: int
    can_message: int
    # In this month.
    spent: int


class NewGroup(Shape):
    id: UUID
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    rule: GroupRule


# ---------- feedback
class GuestRating(Shape):
    bill: UUID
    stars: int
    reasons: list[WentWrong]
    words: str
    at: int
    # "Table 7"
    place: str
    number: str
    # One of the last 7 days. Kosh's suggestions are about these.
    recent: bool
    # Everyone can read it. Older ones are only for the owner.
    is_public: bool
    hidden: HideReason | None


class HideComment(Shape):
    # Null shows the words again.
    why: HideReason | None


class AdviceStep(Shape):
    todo: str
    why: str
    opens: Literal["roster", "menu", "customer"] | None
    customer: UUID | None


class FeedbackAdvice(Shape):
    summary: str
    steps: list[AdviceStep]
    # Whether the AI wrote the words. The numbers are always Kosh's own.
    by_ai: bool


class FeedbackPage(Shape):
    # Of the last 30 days, with every rating.
    guests: int
    average: float
    # The newest first: those below 4 stars, or all of them.
    ratings: list[GuestRating]
    # Whether there are older ones.
    more: bool
    advice: FeedbackAdvice | None


# ---------- points
class LoyaltyRules(Shape):
    on: bool
    rupees_per_point: Annotated[int, Field(ge=1, le=100_000)]
    points_per_rupee: Annotated[int, Field(ge=1, le=1000)]
    use_from: Annotated[int, Field(ge=0, le=100_000)]
    # Months after which points expire, or null for never.
    expiry: Literal[6, 12, 24] | None


class LoyaltyResult(Shape):
    settings: LoyaltyRules
    # In this month.
    given: int
    used: int
    guests: int


# ---------- contacts from a file
class ContactColumn(Shape):
    name: str
    goes_to: ContactField
    example: str


class ContactImport(Shape):
    file: str
    rows: int
    ready: int
    known: int
    wrong: int
    columns: list[ContactColumn]


class ColumnChoice(Shape):
    index: Annotated[int, Field(ge=0, lt=40)]
    goes_to: ContactField


class WrongContacts(Shape):
    columns: list[str]
    rows: list[list[str]]


class AddContacts(Shape):
    # Whether all of them said yes to offers.
    agreed: bool
