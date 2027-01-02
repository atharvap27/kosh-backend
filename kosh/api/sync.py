"""What a till, a captain's phone or the kitchen screen did without a connection, and what they need to go on alone."""

import inspect
import time
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import structlog
from fastapi import APIRouter, Request
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from kosh import billing, cash, customers, kitchen, menu, orders
from kosh.api import sync_shapes as shape
from kosh.api.access import app_of, biller, cook, cookie_of, device, staff, till
from kosh.api.convert import dish, rights_shape, staff_member
from kosh.api.devices import kitchen_people
from kosh.api.routing import WAITING, Endpoint, Enter, database_of, reads
from kosh.billing import RESTAURANT_SERVICE
from kosh.billing.states import place_of_supply
from kosh.core import checks, commands, live
from kosh.core.context import CheckedPin, Context, GivenNumber, Sent
from kosh.core.problems import Problem, not_allowed, not_found
from kosh.core.secrets import keyed_digest
from kosh.core.times import from_milliseconds, milliseconds, now
from kosh.counter import catching_up, here, team
from kosh.counter.bills import rules_now
from kosh.identity import devices, people, pins
from kosh.printing.printers import printers

router = APIRouter()
log = structlog.get_logger("kosh")

# The till sends the rest with its next request, so that no request runs into a time limit.
WORKS_FOR = 15
RIGHT_OF: dict[Enter, str | None] = {staff: None, biller: "bill.make", till: "bill.make", cook: "dish.ready"}
SIGN_IN = "sign_in"
# Never kept with a change that is put aside.
SECRETS = {"key", "proof", "mobile", "cardLast4", "approvalCode", "reference"}


async def _enter(request: Request, context: Context) -> bool:
    """Whether this device was removed. Then it may still send what it did before."""
    try:
        await device(request, context)
    except Problem:
        app = app_of(request)
        key = request.cookies.get(cookie_of(app), "")
        row = await devices.enter_removed(context, key) if key and app in ("counter", "kitchen") else None
        if row is None:
            raise
        request.state.removed_at = row.removed_at
        return True
    context.approval = context.person = None
    return False


# ---------- catching up
@router.post("/sync")
async def sync(request: Request, body: shape.SyncWish) -> shape.SyncResult:
    """Does the changes of one device in their order, each once and each in its own transaction."""
    started, aside, kots, topics = time.monotonic(), [], [], set[str]()
    last, is_removed = 0, False
    async with database_of(request).transaction() as tx:
        context = Context(tx)
        is_removed = await _enter(request, context)
        await catching_up.note_clock(context, from_milliseconds(body.now))
        last, restaurant = await commands.last_of_line(context), context.restaurant_id
    for content in body.commands:
        if time.monotonic() - started > WORKS_FOR:
            break
        number = content.get("number")
        if not isinstance(number, int) or number <= 0:
            number = last + 1
        if number > last + 1 and number > body.oldest:
            break
        done = await _do(request, number, content)
        topics |= done.topics
        last = max(last, number)
        if done.was_set_aside:
            aside.append(done.command)
        kots += done.kots
    async with database_of(request).transaction() as tx:
        context = Context(tx)
        await _enter(request, context)
        numbers = await kitchen.numbers_of(context, kots) if kots else {}
    if topics:
        await live.tell(restaurant, sorted(topics), body.commands[-1].get("id") and _uuid(body.commands[-1]["id"]))
    request.state.changed = sorted(topics)
    return shape.SyncResult(now=milliseconds(now()), last=last, kots=numbers, set_aside=aside, removed=is_removed)


class _Done:
    def __init__(self, command: UUID) -> None:
        self.command = command
        self.topics: set[str] = set()
        self.was_set_aside = False
        self.kots: list[UUID] = []


async def _do(request: Request, number: int, content: dict[str, Any]) -> _Done:
    """One change. If the server cannot do it, it is kept for a person, and a bill that it was about is marked."""
    done = _Done(_uuid(content.get("id")))
    try:
        command = shape.Command.model_validate({**content, "number": number})
        if isinstance(command.body, dict) and command.body.get("kot"):
            done.kots.append(_uuid(command.body["kot"]))
        async with database_of(request).transaction() as tx:
            context = Context(tx, command=command.id)
            is_new = await _as_sent(request, context, command, content)
            if is_new:
                await _work(context, command)
        await context.hand_over_jobs()
        done.topics = set(context.topics) if is_new else {"everything"}
    except OperationalError, InterfaceError:
        raise
    except (Problem, ValidationError, DBAPIError, LookupError, ValueError, TypeError, RuntimeError) as error:
        why = _why(error)
        log.warning("change set aside", number=number, what=str(content.get("what"))[:60], why=why)
        async with database_of(request).transaction() as tx:
            context = Context(tx, command=done.command)
            await _enter(request, context)
            await _set_aside(context, number, content, why)
        done.was_set_aside, done.topics = True, {"everything"}
    return done


async def _as_sent(request: Request, context: Context, command: shape.Command, content: dict[str, Any]) -> bool:
    """Makes this transaction what the device was at that moment. False if this was done before."""
    is_removed = await _enter(request, context)
    await commands.last_of_line(context)
    asked = keyed_digest("command", "sync", command.what)
    if await commands.answered_before(context, command.id, asked, command.number) is not None:
        return False
    at = min(from_milliseconds(command.at), now())
    context.person = command.by
    context.sent = Sent(
        at, command.day,
        {each.order: GivenNumber(each.year, each.number, each.text) for each in command.numbers},
        tuple(CheckedPin(each.id, each.person, each.action, each.amount, at, each.proof) for each in command.approvals),
    )  # fmt: skip
    await context.tx.run("select set_config('kosh.at', :at, true)", at=at.isoformat())
    if is_removed and at > request.state.removed_at and context.device:
        await checks.add(context, "device-removed", context.device, device=str(context.device))
    return True


async def _work(context: Context, command: shape.Command) -> None:
    if command.what == SIGN_IN:
        await _sign_in(context, shape.OfflineSignIn.model_validate(command.body))
        return
    enter, work = WAITING[command.what]
    values = _values(work, command)
    await _check_person(context, enter, command, values)
    await work(context, **values)


async def _sign_in(context: Context, wish: shape.OfflineSignIn) -> None:
    if not await pins.is_proof(context, wish.person, wish.proof, ["sign-in", wish.key]):
        # Their PIN may have changed meanwhile. What they do next is marked, too.
        await checks.add(context, "not-allowed", _person_here(context, wish.person), action=SIGN_IN)
        return
    await pins.sign_in(context, wish.person, wish.key)
    await team.came_in(context, wish.person)
    context.changed("session")


async def _check_person(context: Context, enter: Enter, command: shape.Command, values: dict[str, Any]) -> None:
    """It happened already, so it is written down. If this person may not do it, the owner hears about it."""
    if not (await people.names(context, [command.by])).get(command.by):
        raise not_found("This person")
    if enter is till and context.till is None:
        raise not_allowed()
    right = RIGHT_OF[enter]
    may = right is None or right in await people.rights_of(context, command.by)
    if not may or not await pins.was_signed_in(context, command.by):
        subject = _order_of(command.where, command.body) or _person_here(context, command.by)
        await checks.add(context, "not-allowed", subject, action=command.what)


def _person_here(context: Context, person: UUID) -> UUID:
    """So that the owner is asked once a day about each person at each device."""
    day = (context.sent.at if context.sent else now()).toordinal()
    return catching_up.missing_id(context.device or person, person.int + day)


def _why(error: Exception) -> str:
    """For the log and for support, so without anything that somebody typed."""
    if isinstance(error, Problem):
        return error.detail
    if isinstance(error, ValidationError):
        places = [".".join(map(str, each["loc"])) for each in error.errors(include_input=False, include_url=False)]
        return f"Does not fit: {', '.join(places)}"
    return type(error).__name__


def _values(work: Endpoint, command: shape.Command) -> dict[str, Any]:
    """The same checks as for a request that comes at once."""
    _context, *others = inspect.signature(work, eval_str=True).parameters.values()
    values = {}
    for each in others:
        content = command.body if each.name == "body" else command.where[each.name]
        values[each.name] = TypeAdapter(each.annotation).validate_python(content)
    return values


async def _set_aside(context: Context, number: int, content: dict[str, Any], why: str) -> None:
    await commands.last_of_line(context)
    if context.command is None:
        raise RuntimeError("Each change has an ID here")
    what = str(content.get("what"))[:60]
    if await commands.answered_before(context, context.command, keyed_digest("command", "sync", what), number) is None:
        await commands.set_aside(context, number, _without_secrets(content), why)
        order = _order_of(content.get("where"), content.get("body"))
        if order:
            amount = content["body"].get("amount") if isinstance(content.get("body"), dict) else 0
            await catching_up.mark_order(context, order, what, amount if isinstance(amount, int) else 0)


def _order_of(where: object, body: object) -> UUID | None:
    """The bill that a change is about, if it is about one."""
    for place, name in ((where, "bill"), (body, "bill"), (body, "id")):
        if isinstance(place, dict) and isinstance(place.get(name), str):
            try:
                return UUID(place[name])
            except ValueError:
                return None
    return None


def _without_secrets(content: Any) -> Any:
    if isinstance(content, dict):
        return {name: _without_secrets(value) for name, value in content.items() if name not in SECRETS}
    return [_without_secrets(each) for each in content] if isinstance(content, list) else content


def _uuid(text: object) -> UUID:
    """A change without a readable ID gets one that stays the same when it comes again."""
    try:
        return UUID(str(text))
    except ValueError:
        return UUID(bytes=keyed_digest("no id", str(text))[:16])


# ---------- each minute
@router.post("/till/heartbeat")
async def heartbeat(request: Request, body: shape.Heartbeat) -> shape.HeartbeatAnswer:
    async with database_of(request).transaction() as tx:
        context = Context(tx)
        is_removed = await _enter(request, context)
        await catching_up.note_clock(context, from_milliseconds(body.now))
        last = await commands.last_of_line(context)
        await catching_up.report(context, body.waiting, body.waiting_bills, body.year or "", body.last_bill)
    return shape.HeartbeatAnswer(now=milliseconds(now()), last=last, removed=is_removed)


# ---------- what a device keeps
@router.get("/till/copy")
@reads(device)
async def get_copy(context: Context) -> shape.TillCopy:
    """Everything that the screens do not ask for by themselves, but a till needs once it is alone."""
    place, last = await here(context), await commands.last_of_line(context)
    details, rules = place.details, await rules_now(context, place)
    dishes = await menu.sold_now(context, place.outlet, place.zone, with_gst=place.charges_gst, when="any-time")
    return shape.TillCopy(
        now=milliseconds(now()), last=last, zone=place.zone, day_ends=place.day_ends.hour * 60 + place.day_ends.minute,
        last_closed=await cash.last_closed(context, place.outlet),
        next_takeaway=int(await orders.next_takeaway(context, place.outlet, place.day)),
        people=await _people(context),
        dishes=[
            shape.CopyDish(dish=dish(row), hindi=row.name_hindi, hsn=row.hsn or RESTAURANT_SERVICE, sold_from=row.sold_from, sold_to=row.sold_to)
            for row in dishes
        ],
        series=[await _series(context, starts) for starts in _years(place.calendar_day)] if context.till else [],
        rules=shape.CopyRules(
            rounding=rules.rounding, service_gst=rules.service_gst / 100, points_per_rupee=rules.points_for_rupee,
            charges_gst=place.charges_gst,
        ),
        seller=shape.CopySeller(
            title="Bill of supply" if details.gst_on_food == "composition" or not place.charges_gst else "Tax invoice",
            name=", ".join(part for part in (details.name, details.outlet) if part), legal_name=details.legal_name or details.name,
            address=details.address, phone=details.phone, gstin=details.gstin, fssai=details.fssai,
            place_of_supply=place_of_supply(details.gstin), message=details.message, upi_id=details.upi_id, upi_qr=details.upi_qr,
            paper=details.paper, hindi=details.hindi, customer=details.customer, kitchen_prices=details.kitchen_prices,
        ),
        printers=[
            shape.CopyPrinter(name=row.name, prints=row.prints, station=row.station)
            for row in await printers(context, place.outlet)
        ],
        dues=await customers.all_dues(context) if context.till else {},
    )  # fmt: skip


def _years(today: date) -> list[date]:
    """The first day of this financial year, and from March on also of the next."""
    first = date(today.year if today.month >= 4 else today.year - 1, 4, 1)
    soon = (today + timedelta(days=31)).replace(day=1)
    return [first, soon] if soon.month == 4 else [first]


async def _series(context: Context, starts: date) -> shape.CopySeries:
    place = await here(context)
    year = billing.financial_year(starts)
    series = billing.Series(place.outlet, context.till, place.details.prefix, year)
    letter, last = await billing.letter_and_last(context, series)
    return shape.CopySeries(
        year=year, starts=starts, before=billing.prefix_in(series.prefix, year) + letter, short=letter, last=last
    )


async def _people(context: Context) -> list[shape.CopyPerson]:
    """Only those who may use this device, or agree to something on it."""
    found = []
    in_kitchen = {row.id for row in await kitchen_people(context)} if context.app != "Counter" else set()
    for row in await people.people_at(context, context.outlet_id):
        rights = await people.rights_of(context, row.id)
        if context.app == "Counter" and rights.keys() & {"bill.make", "bill.void", "day.close"}:
            found.append((row, rights, "bill.make" in rights))
        elif context.app != "Counter" and (row.id in in_kitchen or "bill.void" in rights):
            found.append((row, rights, row.id in in_kitchen))
    for row in await people.owners_with_pin(context):
        found.append((row, await people.rights_of(context, row.id), False))
    known = {each.person: each for each in await pins.device_checks(context, [row.id for row, _, _ in found])}
    return [
        shape.CopyPerson(
            person=staff_member(row), rights=rights_shape(rights), works_here=works_here,
            salt=known[row.id].salt if row.id in known else None, expected=known[row.id].expected if row.id in known else None,
        )
        for row, rights, works_here in found
    ]  # fmt: skip
