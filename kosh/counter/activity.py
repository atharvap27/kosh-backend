""" "Who did what": the lines of the audit log in words, for the owner."""

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any, Literal, NamedTuple
from uuid import UUID

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.times import now
from kosh.core.words import money

type Group = Literal["dishes", "discounts", "refunds", "prices", "people", "other"]


class Line(NamedTuple):
    """A line of the log, with the names that its sentence needs."""

    amount: int
    before: dict[str, Any]
    after: dict[str, Any]
    # The number of the bill that it is about, or the name of the person.
    bill: str
    person: str
    # Whether people did it to themselves, such as setting their own PIN.
    is_self: bool


def _because(line: Line) -> str:
    return f". {line.after['reason']}" if line.after.get("reason") else ""


def _dish(line: Line) -> str:
    """ "Cancelled 1 Butter Naan, Table 7, ₹60. Ordered by mistake" """
    said = line.after
    cooked = (
        {True: ", wasted", False: ", not wasted"}.get(bool(said["wasted"]), "")
        if said.get("wasted") is not None
        else ""
    )
    where = said.get("place") or f"bill {line.bill}"
    return f"Cancelled {said['quantity']} {said['dish']}, {where}, {money(line.amount)}{cooked}{_because(line)}"


def _check(line: Line) -> str:
    said = {
        "give-back": "give it back", "keep": "keep it", "gave-back": "given back by hand", "was-printed": "written up from the paper",
        "never-printed": "never printed", "look-again": "it is there now",
    }.get(line.after["answer"], "seen")  # fmt: skip
    about = {
        "extra-payment": "A guest paid too much", "refund-failed": "A refund did not arrive",
        "not-allowed": "Something was done without a manager", "paid-twice": "A payment came twice",
        "missing-bill": f"Bill {line.after.get('bill')} never came", "changed-twice": "Two devices changed one bill",
        "different-sum": "A paper had another sum", "late": "A bill came after the day was closed",
        "wrong-clock": "The clock of a till was wrong", "device-removed": "A till went away with bills on it",
    }[line.after["kind"]]  # fmt: skip
    return f"{about}{f', {money(line.amount)}' if line.amount else ''}: {said}"


def _price(line: Line) -> str:
    where = f" {line.after['where']}" if line.after.get("where") else ""
    old, new = line.before.get("price"), line.after.get("price")
    if new is None:
        return f"{line.after['dish']} has its usual price again{where}"
    return f"Price of {line.after['dish']}{where}, {f'{money(old)}, now ' if old is not None else ''}{money(new)}"


SETTINGS = {
    "name": "name", "phone": "phone", "address": "address", "fssai": "FSSAI number", "gst_registration_id": "GSTIN", "without_gstin": "GSTIN",
    "day_ends_at": "end of the business day", "prefix": "bill numbers", "paper": "paper width", "rounding": "rounding", "hindi": "dish names in Hindi",
    "upi_qr": "UPI QR on the bill", "customer": "customer on the bill", "service_charge": "service charge", "kitchen_prices": "kitchen copy",
    "message": "message on the bill", "ways_to_pay": "ways to pay", "upi_id": "UPI ID", "opening_cash": "opening cash",
    "online_charge": "charge for paying online", "later_limit": "limit for paying later", "discount_limit": "limit for discounts",
    "google_link": "Google review link", "loyalty": "loyalty points", "z_report_to": "number for the Z report", "accountant_mobile": "accountant's number",
}  # fmt: skip


def _settings(line: Line) -> str:
    names = dict.fromkeys(SETTINGS.get(name, name) for name in line.after)
    return f"Changed in Settings: {', '.join(names)}"


def _roles(line: Line) -> str:
    return f"Changed what a role may do: {', '.join(line.after) or 'removed one'}"


def _how_many(people: int) -> str:
    return "1 person" if people == 1 else f"{people} people"


def _how_many_days(days: int) -> str:
    return "1 day" if days == 1 else f"{days} days"


def _offer(line: Line) -> str:
    name, day = line.after["name"], line.after["day"]
    to = [_how_many(line.after["people"])] if line.after["people"] else []
    if line.after.get("instagram"):
        to.append("Instagram")
    return f"Approved the offer {name} for {' and '.join(to)}{f', on {day}' if day else ''}"


def _imported(line: Line) -> str:
    said = line.after
    return f"Read a menu: {said['added']} new and {said['changed']} changed dishes"


def _export(line: Line) -> str:
    said = line.after
    return f"Exported {said['what']}, {said['from']} to {said['to']}" + (
        " for the accountant" if said["format"] == "whatsapp" else ""
    )


SALARY_WAYS = {"bank": "bank account", "upi": "UPI ID", "cash": "cash"}
HIDDEN = {"insults": "insults", "private": "private details"}

# Every action that is written down must have its words here. A test looks for those that are missing.
WORDS: dict[str, tuple[Group, Callable[[Line], str]]] = {
    "dish.cancelled": ("dishes", _dish),
    "bill.cancelled": ("dishes", lambda line: f"Cancelled bill {line.bill}, {money(line.amount)}{_because(line)}"),
    "discount.large": ("discounts", lambda line: f"{money(line.amount)} off bill {line.bill}{_because(line)}"),
    "bill.refunded": ("refunds", lambda line: f"Refund of {money(line.amount)} on bill {line.bill}{_because(line)}"),
    "bill.voided": ("refunds", lambda line: f"Bill {line.bill} is void, {money(line.amount)}{_because(line)}"),
    "bill.lower": (
        "refunds",
        lambda line: f"Bill {line.bill} was printed again and is lower. {money(line.after['before'])}, now {money(line.after['now'])}",
    ),
    "bill.taken-over": ("other", lambda line: f"Took over bill {line.bill} from another till, {money(line.amount)}"),
    "bill.unpaid": ("refunds", lambda line: f"Bill {line.bill} was not paid, {money(line.amount)}{_because(line)}"),
    "check.answered": ("refunds", _check),
    "price.changed": ("prices", _price),
    "gst.changed": ("prices", lambda line: "Changed the GST on food"),
    "dish.added": ("prices", lambda line: f"New dish: {line.after['dish']}"),
    "dish.removed": ("prices", lambda line: f"Removed the dish {line.before['dish']}"),
    "menu.imported": ("prices", _imported),
    "customer.invited": ("other", lambda line: f"Invited back {line.after['name']}"),
    "idea.approved": ("other", lambda line: f"Approved the idea: {line.after['title']}"),
    "idea.stopped": ("other", lambda line: f"Stopped the idea: {line.after['title']}"),
    "access.given": ("people", lambda line: f"{line.person} can open the Back office"),
    "access.taken": ("people", lambda line: f"{line.person} can no longer open the Back office"),
    "person.added": ("people", lambda line: f"Added {line.person}, {line.after['title']}"),
    "person.removed": ("people", lambda line: f"Removed {line.person}"),
    "dues.received": ("other", lambda line: f"Received {money(line.amount)} for old bills by {'UPI' if line.after['way'] == 'upi' else line.after['way']}"),
    "person.role": ("people", lambda line: f"{line.person} was {line.before['title']}, now {line.after['title']}"),
    "person.pin": ("people", lambda line: "Set their own PIN" if line.is_self else f"New PIN for {line.person}"),
    "person.joined": ("people", lambda line: f"{line.person} joined on {line.after['day']}"),
    "person.pay": (
        "people", lambda line: f"Pay of {line.person} is {money(line.after['monthly'])} a month and {money(line.after['overtime'])} for an hour of overtime",
    ),
    "person.salary": ("people", lambda line: f"Changed where the salary of {line.person} goes: {SALARY_WAYS[line.after['way']]}"),
    "advance.given": ("people", lambda line: f"Advance of {money(line.amount)} for {line.person}"),
    "overtime.set": ("people", lambda line: f"Overtime of {line.person} in {line.after['month']}: {line.after['hours']} hours"),
    "pay.approved": ("people", lambda line: f"Approved the pay for {line.after['month']}, {money(line.amount)}"),
    "pay.paid": ("people", lambda line: f"Pay for {line.after['month']}: {_how_many(line.after['people'])} marked {line.after['as']}"),
    "pay.exported": ("people", lambda line: f"Exported the pay for {line.after['month']}, {line.after['format']}"),
    "attendance.marked": ("people", lambda line: f"Attendance for {line.after['day']} was marked or changed"),
    "attendance.filled": ("people", lambda line: f"Decided about {_how_many_days(line.after['days'])} that nobody marked in {line.after['month']}"),
    "pin.locked": ("people", lambda line: f"5 wrong PINs for {line.person}. Locked for 5 minutes"),
    "pin.unlocked": ("people", lambda line: f"Unlocked {line.person}"),
    "roles.changed": ("people", _roles),
    "razorpay.connected": ("other", lambda line: f"Connected a Razorpay account{' for tests' if line.after['is_test'] else ''}"),
    "razorpay.disconnected": ("other", lambda line: "Disconnected the Razorpay account"),
    "instagram.connected": ("other", lambda line: f"Connected the Instagram account {line.after['name']}"),
    "instagram.disconnected": ("other", lambda line: "Disconnected the Instagram account"),
    "device.paired": ("people", lambda line: f"{line.after['name']} was connected"),
    "device.removed": ("people", lambda line: f"{line.before['name']} was removed"),
    "printer.added": ("people", lambda line: f"Added the printer {line.after['name']}"),
    "printer.removed": ("people", lambda line: f"Removed the printer {line.before['name']}"),
    "bill.printed-again": ("other", lambda line: f"Printed bill {line.bill} again, {money(line.amount)}"),
    "account.over-limit": ("other", lambda line: f"Bill {line.bill} on account, over the limit, {money(line.amount)}"),
    "cash.paid-out": ("other", lambda line: f"Cash paid out, {money(line.amount)}. {line.after['what_for']}"),
    "day.open-orders": ("other", lambda line: "Closed the day while tables were eating"),
    "day.closed": ("other", lambda line: f"Closed the day, Z report {line.after['report']}, {money(line.amount)}"),
    "order.accepted": ("other", lambda line: f"Accepted {line.after['what']}, {money(line.amount)}"),
    "order.refused": ("other", lambda line: f"Rejected {line.after['what']}, {money(line.amount)}{_because(line)}"),
    "order.taken-back": (
        "other", lambda line: f"Put order {line.after['number']} back to waiting, {money(line.amount)}",
    ),
    "gstin.corrected": (
        "other", lambda line: f"GSTIN on bill {line.bill}: {line.before['gstin']}, now {line.after['gstin']}",
    ),
    "stock.adjusted": (
        "other", lambda line: f"Stock of {line.after['item']}: {line.before['quantity']}, now {line.after['quantity']}{_because(line)}",
    ),
    "recipes.accepted": ("other", lambda line: f"Accepted {line.after['recipes']} recipes that Kosh wrote"),
    "stock.counted": ("other", lambda line: f"Counted the stock. {line.after['changed']} items were different"),
    "stock.thrown-away": (
        "other", lambda line: f"Threw away {line.after['quantity']} {line.after['item']}, {money(line.amount)}{_because(line)}",
    ),
    "purchase.received": ("other", lambda line: f"Received PO {line.after['number']} from {line.after['supplier']}, {money(line.amount)}"),
    "supplier.paid": ("other", lambda line: f"{money(line.amount)} to {line.after['supplier']} marked paid, {line.after['how']}"),
    "customer.removed": ("other", lambda line: "Deleted a customer with their number and notes"),
    "contacts.added": ("other", lambda line: f"Added {line.after['people']} customers from a file"),
    "customer.message": ("other", lambda line: "Wrote a message to a customer"),
    "comment.hidden": ("other", lambda line: f"Hid the comment about bill {line.bill}, because of {HIDDEN[line.after['why']]}"),
    "comment.shown": ("other", lambda line: f"Shows the comment about bill {line.bill} again"),
    "offer.approved": ("other", _offer),
    "settings.changed": ("other", _settings),
    "plan.changed": ("other", lambda line: f"Chose the plan {line.after['plan']}"),
    "outlet.added": ("other", lambda line: f"Added the outlet {line.after['name']}"),
    "tables.new_codes": ("other", lambda line: "Made new QR codes for the tables. The old ones stopped working"),
    "export": ("other", _export),
    "restaurant.registered": ("other", lambda line: "Started with Kosh"),
}  # fmt: skip


class Done(NamedTuple):
    id: UUID
    at: datetime
    # "Kosh" if nobody did it, such as a payment that Razorpay confirmed.
    who: str
    what: str
    agreed_by: str
    # The till checked the PIN itself, without a connection.
    agreed_offline: bool
    # The name of the device, or null for the Back office.
    device: str | None


async def lines(
    context: Context, group: Group | None, person: UUID | None, before: UUID | None, most: int
) -> list[Done]:
    """The newest first, of everyone or of one person. `before` is the last line that is shown already."""
    actions = [action for action, (own, _) in WORDS.items() if group in (None, own)]
    rows: Sequence[Row[Any]] = await context.tx.all(
        "select a.id, a.at, a.action, coalesce(a.amount, 0) as amount, coalesce(a.before, '{}') as before, coalesce(a.after, '{}') as after,"
        " a.person_id = a.subject_id as is_self, coalesce(w.name, 'Kosh') as who, coalesce(y.name, '') as agreed_by, coalesce(v.was_offline, false) as agreed_offline, d.name as device,"
        " coalesce(s.name, '') as person, coalesce((select n.short from billing.bill_numbers n where n.order_id = a.subject_id"
        "   order by n.number desc limit 1), '') as bill"
        " from core.audit_log a left join identity.people w on w.id = a.person_id left join identity.people y on y.id = a.approver_id"
        " left join identity.approvals v on v.id = a.approval_id left join identity.devices d on d.id = a.device_id left join identity.people s on s.id = a.subject_id"
        " where (a.outlet_id = :outlet or a.outlet_id is null) and a.action = any(:actions)"
        " and (cast(:person as uuid) is null or a.person_id = :person)"
        " and (cast(:before as uuid) is null or (a.at, a.id) < (select at, id from core.audit_log where id = :before))"
        " order by a.at desc, a.id desc limit :most",
        outlet=context.outlet, actions=actions, person=person, before=before, most=most,
    )  # fmt: skip
    return [
        Done(
            row.id, row.at, row.who,
            WORDS[row.action][1](Line(row.amount, row.before, row.after, row.bill, row.person, bool(row.is_self))),
            row.agreed_by if row.agreed_by != row.who else "", row.agreed_offline, row.device,
        )
        for row in rows
    ]  # fmt: skip


# Fewer cancelled dishes in a week are nothing to talk about.
MANY = 3


async def cancels_often(context: Context) -> Row[Any] | None:
    """Who cancelled far more cooked dishes in the last 7 days than usual: `by`, `dishes`, `amount`, and how many a manager `agreed` to.
    "Usual" is what they and the others did in the three weeks before."""
    return await context.tx.one(
        "with cooked as (select a.person_id, (a.after->>'quantity')::integer as dishes, a.amount, a.approver_id is not null as is_agreed,"
        "   a.at > :week as is_new from core.audit_log a where a.outlet_id = :outlet and a.action = 'dish.cancelled'"
        "   and a.after->>'wasted' = 'true' and a.at > :before and a.person_id is not null),"
        " each as (select person_id, coalesce(sum(dishes) filter (where is_new), 0) as dishes, coalesce(sum(amount) filter (where is_new), 0)::bigint as amount,"
        "   coalesce(sum(dishes) filter (where is_new and is_agreed), 0) as agreed, coalesce(sum(dishes) filter (where not is_new), 0) / 3.0 as usual"
        "   from cooked group by 1)"
        " select p.name as by, e.dishes, e.amount, e.agreed from each e join identity.people p on p.id = e.person_id"
        " where e.dishes >= :many and e.dishes > 2 * e.usual"
        " and e.dishes > 2 * coalesce((select avg(o.dishes) from each o where o.person_id <> e.person_id), 0) order by e.dishes desc, e.amount desc limit 1",
        outlet=context.outlet_id, week=now() - timedelta(days=7), before=now() - timedelta(days=28), many=MANY,
    )  # fmt: skip
