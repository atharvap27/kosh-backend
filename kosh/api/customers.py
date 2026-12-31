"""Customers in the Back office: the list, one customer, groups, points and contacts from a file."""

import asyncio
from collections.abc import Callable
from datetime import date, timedelta
from typing import Annotated, Any
from urllib.parse import unquote
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, Header, Query
from sqlalchemy import Row

from kosh import ai, billing, cash, customers, messaging, orders, promote
from kosh.api import customer_shapes as shape
from kosh.api.access import office_right
from kosh.api.bill_shapes import Due
from kosh.api.routing import changes, reads
from kosh.assistant import advice, winning
from kosh.core import audit, redis, sheets
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.core.times import milliseconds
from kosh.counter import forgetting, here, paying
from kosh.counter.bills import long_place
from kosh.customers import contacts, feedback, invitations, people
from kosh.payments import Proof

router = APIRouter()
may_manage = office_right("customers.manage")
MOST_SHOWN = 500
BEST = 5
FEEDBACK_DAYS = 30


# ---------- people
def _row(row: Row[Any]) -> dict[str, Any]:
    names = ("id", "mobile", "name", "visits", "spent", "last_visit", "since", "likes", "agreed", "points", "note")
    return {name: getattr(row, name) for name in names} | {
        "group": row.group_name,
        "average_bill": people.average(row),
        "birthday": people.birthday_text(row.birth_day, row.birth_month),
    }


@router.get("/office/customers")
@reads(may_manage)
async def get_customers(
    context: Context,
    group: shape.Group | None = None,
    sort: shape.Order = "last",
    # Not in the address, because it may be a mobile number, and addresses end up in logs.
    find: Annotated[str, Header(alias="X-Kosh-Find", max_length=300)] = "",
) -> shape.CustomerList:
    place = await here(context)
    everyone = await people.everyone(context, place.zone, place.day)
    text = unquote(find).strip().lower()
    digits = "".join(each for each in text if each.isdigit())
    found = [
        row
        for row in everyone
        if group in (None, row.group_name)
        and (not text or text in row.name.lower() or (len(digits) > 2 and digits in row.mobile))
    ]
    if sort != "last":
        worth: dict[shape.Order, Callable[[Row[Any]], int]] = {
            "spent": lambda row: row.spent, "visits": lambda row: row.visits, "average": people.average, "points": lambda row: row.points,
        }  # fmt: skip
        found.sort(key=worth[sort], reverse=True)
    groups = [row.group_name for row in everyone]
    return shape.CustomerList(
        people=[shape.CustomerRow(**_row(row)) for row in found[:MOST_SHOWN]],
        more=max(0, len(found) - MOST_SHOWN),
        counts=shape.GroupCounts(
            all=len(groups), regular=groups.count("Regular"), away=groups.count("Not seen lately"), new=groups.count("New")
        ),
        owing=[shape.Owing(**row._asdict()) for row in await people.owing(context)],
    )  # fmt: skip


@router.get("/office/customers/overview")
@reads(may_manage)
async def get_customer_overview(context: Context) -> shape.CustomerOverview:
    place = await here(context)
    everyone = await people.everyone(context, place.zone, place.day)
    first = place.day.replace(day=1)
    came = [row for row in everyone if row.last_visit and row.last_visit >= first]
    new = [row for row in came if row.since >= first]
    points, rules = sum(row.points for row in everyone), await customers.loyalty(context)
    missing = await winning.missing(context, place)

    def best(worth: Callable[[Row[Any]], int]) -> list[shape.Guest]:
        rows = sorted((row for row in everyone if worth(row) > 0), key=worth, reverse=True)[:BEST]
        return [shape.Guest(id=row.id, name=row.name, visits=row.visits, amount=row.spent) for row in rows]

    return shape.CustomerOverview(
        known=len(everyone), came_this_month=len(came), came_back=len(came) - len(new), new_this_month=len(new),
        points=points, points_worth=points * 100 // rules.points_for_rupee,
        top_spenders=best(lambda row: row.spent), most_visits=best(lambda row: row.visits),
        missing=len(missing), missing_agreed=sum(each.row.agreed for each in missing), missing_a_month=sum(each.a_month for each in missing),
        messages_waiting=sum(row.state == "waiting" for row in await invitations.every(context)),
    )  # fmt: skip


@router.get("/office/dues")
@reads(may_manage)
async def get_pay_later(context: Context) -> shape.PayLater:
    place = await here(context)
    return shape.PayLater(
        owing=[shape.Owing(**row._asdict()) for row in await people.owing(context)],
        months=[shape.DuesMonth(**row._asdict()) for row in await people.dues_by_month(context, place.day)],
        limit=place.details.later_limit if "later" in place.details.ways_to_pay else None,
    )


@router.post("/office/customers/{customer}/dues/payments", status_code=204)
@changes(may_manage)
async def receive_dues(context: Context, customer: UUID, body: shape.MoneyReceived) -> None:
    """Someone paid the owner for old bills. Cash is put into a till, so the day close counts it."""
    await paying.pay_dues(context, customer, body.way, body.amount, Proof(reference=body.reference), is_owner_sure=True)
    await audit.note(context, "dues.received", subject=customer, amount=body.amount, after={"way": body.way})


@router.get("/office/customers/{customer}")
@reads(may_manage)
async def get_customer(context: Context, customer: UUID) -> shape.CustomerProfile | None:
    place = await here(context)
    row = await people.one(context, customer, place.zone, place.day)
    if row is None:
        return None
    still_open = [
        shape.Visit(
            day=None, place=await long_place(context, order), amount=None,
            dishes=list(dict.fromkeys(line.name for line in sorted(order.lines, key=lambda each: -each.unit_price))),
        )
        for order in await orders.open_orders(context, context.outlet_id) if order.customer_id == customer
    ]  # fmt: skip
    dues = await customers.dues(context, customer)
    numbers = await billing.numbers_of(context, [due.order for due in dues])
    return shape.CustomerProfile(
        **_row(row),
        dues=[Due(bill_number=numbers.get(due.order, ""), at=milliseconds(due.at), amount=due.amount) for due in dues],
        history=still_open + [shape.Visit(**visit._asdict()) for visit in await people.bills_of(context, customer, place.day)],
        favourites=[shape.Favourite(**each._asdict()) for each in await people.favourites(context, customer, place.day)],
    )  # fmt: skip


@router.post("/office/customers", status_code=204)
@changes(may_manage)
async def add_office_customer(context: Context, body: shape.NewCustomerDetails) -> None:
    await people.save_new(context, body.id, body.mobile, body.name, body.birthday, body.note, agreed=body.agreed)
    context.changed("customers")


@router.put("/office/customers/{customer}", status_code=204)
@changes(may_manage)
async def save_customer(context: Context, customer: UUID, body: shape.CustomerDetails) -> None:
    await people.save(context, customer, body.name, body.birthday, body.note)
    context.changed("customers", "bills")


@router.put("/office/customers/{customer}/note", status_code=204)
@changes(may_manage)
async def save_customer_note(context: Context, customer: UUID, body: shape.CustomerNote) -> None:
    await people.save_note(context, customer, body.note)
    context.changed("customers", "bills")


@router.put("/office/customers/{customer}/consent", status_code=204)
@changes(may_manage)
async def set_consent(context: Context, customer: UUID, body: shape.Consent) -> None:
    await people.set_agreed(context, customer, agreed=body.agreed)
    context.changed("customers")


@router.delete("/office/customers/{customer}", status_code=204)
@changes(may_manage)
async def delete_customer(context: Context, customer: UUID) -> None:
    await forgetting.customer(context, customer)


@router.post("/office/customers/{customer}/messages")
@changes(may_manage)
async def write_to_customer(context: Context, customer: UUID, body: shape.CustomerMessage) -> bool:
    """False: it was only written down, because there is no connection to WhatsApp for messages yet."""
    known = await customers.get(context, customer)
    await messaging.write_down(context, "personal", customer, known.mobile, body.text)
    await audit.note(context, "customer.message", subject=customer)
    return False


# ---------- messages to guests who stopped coming
@router.get("/office/invitations")
@reads(may_manage)
async def get_invitations(context: Context) -> shape.Invitations:
    place = await here(context)
    missing, run = await winning.missing(context, place), await invitations.last_run(context)
    return shape.Invitations(
        invitations=[
            shape.Invitation(
                id=row.id, customer=row.customer_id, name=row.name, mobile=row.mobile, visits=row.visits, reason=row.reason, percent=row.percent,
                message=winning.shown(row), state=row.state, sent_on=row.decided_at.astimezone(ZoneInfo(place.zone)).date() if row.decided_at else None,
                came_back=row.came_back, spent=row.spent or 0,
            )
            for row in await invitations.every(context)
        ],
        is_writing=run is not None and run.is_running, problem=run.problem if run else None,
        missing=len(missing), missing_agreed=sum(each.row.agreed for each in missing),
    )  # fmt: skip


@router.post("/office/invitations", status_code=204)
@changes(may_manage)
async def write_invitations(context: Context) -> None:
    """Kosh writes in the background, which takes up to a minute."""
    ai.check_connected()
    await redis.limit(f"win-back:{context.restaurant_id}", 5, 86_400, "Kosh wrote often enough today. It can write again tomorrow.")  # fmt: skip
    if not await winning.ask(context):
        raise refused("Kosh is writing already.")


@router.put("/office/invitations/{invitation}", status_code=204)
@changes(may_manage)
async def change_invitation(context: Context, invitation: UUID, body: shape.InvitationText) -> None:
    await invitations.reword(context, invitation, body.message)
    context.changed("customers")


@router.post("/office/invitations/{invitation}/sent", status_code=204)
@changes(may_manage)
async def invitation_sent(context: Context, invitation: UUID) -> None:
    """The owner opened it in their own WhatsApp. The till shows the present from now on."""
    row = await invitations.decide(context, invitation, "sent")
    known = await customers.get(context, row.customer_id)
    await audit.note(context, "customer.invited", subject=row.customer_id, after={"name": known.name})
    context.changed("customers", "bills")


@router.delete("/office/invitations/{invitation}", status_code=204)
@changes(may_manage)
async def refuse_invitation(context: Context, invitation: UUID) -> None:
    await invitations.decide(context, invitation, "refused")
    context.changed("customers")


# ---------- groups
@router.get("/office/customer-groups")
@reads(may_manage)
async def get_groups(context: Context) -> list[shape.CustomerGroup]:
    place = await here(context)
    return [
        shape.CustomerGroup(
            id=group.id, name=group.name, rule=group.rule or None,
            people=len(group.people), can_message=sum(each.agreed for each in group.people),
            spent=sum(each.this_month for each in group.people),
        )
        for group in await people.groups(context, place.zone, place.day)
    ]  # fmt: skip


@router.get("/office/customer-groups/count")
@reads(may_manage)
async def count_group(
    context: Context,
    kind: str,
    value: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    dish: Annotated[str, Query(max_length=80)] = "",
) -> int:
    """How many people a new group would have."""
    place = await here(context)
    return await people.count_matching(context, {"kind": kind, "value": value, "dish": dish}, place.zone, place.day)


@router.post("/office/customer-groups", status_code=204)
@changes(may_manage)
async def add_group(context: Context, body: shape.NewGroup) -> None:
    await people.add_group(context, body.id, body.name, body.rule.model_dump())
    context.changed("customers")


@router.delete("/office/customer-groups/{group}", status_code=204)
@changes(may_manage)
async def delete_group(context: Context, group: UUID) -> None:
    if await promote.waits_for(context, str(group)):
        raise refused("A post still has to go to this group. Take it back in Promote first.")
    await people.remove_group(context, group)
    context.changed("customers")


# ---------- feedback
@router.get("/office/feedback")
@reads(may_manage)
async def get_feedback(
    context: Context, most: Annotated[int | None, Query(ge=1, le=5000)] = None
) -> shape.FeedbackPage:
    """Those below 4 stars of the last 30 days. With `most`, the newest ones, whatever the stars and the day."""
    place = await here(context)
    since, fresh = (place.opening_day - timedelta(days=days - 1) for days in (FEEDBACK_DAYS, advice.DAYS))
    guests, average = await feedback.average(context, since)
    rows = await feedback.not_happy(context, since) if most is None else await feedback.newest(context, most + 1)
    found = await advice.current(context, place)
    return shape.FeedbackPage(
        guests=guests, average=average,
        more=most is not None and len(rows) > most,
        ratings=[
            shape.GuestRating(
                bill=row.order_id, stars=row.stars, reasons=row.reasons, words=row.words, at=milliseconds(row.at), place=row.place,
                number=row.short, recent=row.business_day >= fresh, is_public=row.is_public, hidden=row.hidden,
            )
            for row in rows[:most]
        ],
        advice=shape.FeedbackAdvice(
            summary=found.summary, steps=[shape.AdviceStep(**step._asdict()) for step in found.steps], by_ai=found.by_ai
        ) if found else None,
    )  # fmt: skip


@router.put("/office/feedback/{bill}/hidden", status_code=204)
@changes(may_manage)
async def hide_comment(context: Context, bill: UUID, body: shape.HideComment) -> None:
    """Only the words. The stars stay in public, and guests read why the words are gone."""
    await feedback.hide(context, bill, body.why)
    # Phones of guests hear about "orders".
    context.changed("customers", "orders")


# ---------- points
@router.get("/office/loyalty")
@reads(may_manage)
async def get_loyalty(context: Context) -> shape.LoyaltyResult:
    place, rules = await here(context), await customers.loyalty(context)
    month = cash.start_of(date(place.day.year, place.day.month, 1), place.zone, place.day_ends)
    done = await people.points_since(context, month)
    return shape.LoyaltyResult(
        settings=shape.LoyaltyRules(
            on=rules.is_on, rupees_per_point=rules.paise_for_point // 100, points_per_rupee=rules.points_for_rupee,
            use_from=rules.least_points, expiry=rules.expires_after_months,
        ),
        given=done.given, used=done.used, guests=done.guests,
    )  # fmt: skip


@router.put("/office/loyalty", status_code=204)
@changes(may_manage)
async def save_loyalty(context: Context, body: shape.LoyaltyRules) -> None:
    await people.save_loyalty(
        context, is_on=body.on, paise_for_point=body.rupees_per_point * 100, points_for_rupee=body.points_per_rupee,
        least_points=body.use_from, months=body.expiry,
    )  # fmt: skip
    context.changed("customers", "settings", "session")


# ---------- contacts from a file
@router.get("/office/contacts")
@reads(may_manage)
async def get_contact_import(context: Context) -> shape.ContactImport | None:
    found = await contacts.current(context)
    if found is None:
        return None
    return shape.ContactImport(
        file=found.file, rows=len(found.rows), ready=len(found.ready), known=found.known, wrong=len(found.wrong),
        columns=[
            shape.ContactColumn(
                name=name, goes_to=field, example=next((row[index] for row in found.rows if row[index]), ""),
            )
            for index, (name, field) in enumerate(zip(found.columns, found.goes_to, strict=True))
        ],
    )  # fmt: skip


@router.post("/office/contacts", status_code=204)
@changes(may_manage)
async def read_contacts(
    context: Context,
    body: Annotated[bytes, Body(media_type="application/octet-stream")],
    file: Annotated[str, Query(max_length=200)],
) -> None:
    """The file itself, Excel or CSV. It takes the place of one that nobody finished."""
    rows = await asyncio.to_thread(sheets.read, body, "contacts")
    await contacts.start(context, file, rows)
    context.changed("customers")


@router.put("/office/contacts/columns", status_code=204)
@changes(may_manage)
async def set_contact_column(context: Context, body: shape.ColumnChoice) -> None:
    await contacts.set_column(context, body.index, body.goes_to)
    context.changed("customers")


@router.get("/office/contacts/wrong")
@reads(may_manage)
async def get_wrong_contacts(context: Context) -> shape.WrongContacts:
    found = await contacts.current(context)
    if found is None:
        raise not_found("The file")
    return shape.WrongContacts(columns=found.columns, rows=found.wrong)


@router.post("/office/contacts/people")
@changes(may_manage)
async def add_contacts(context: Context, body: shape.AddContacts) -> int:
    context.changed("customers")
    return await contacts.add_all(context, agreed=body.agreed)


@router.delete("/office/contacts", status_code=204)
@changes(may_manage)
async def cancel_contacts(context: Context) -> None:
    await contacts.stop(context)
    context.changed("customers")
