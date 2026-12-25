"""Pairing a device, and staff who sign in with a PIN."""

from uuid import UUID

from fastapi import APIRouter, Request, Response

from kosh import floor, menu, restaurants
from kosh.api.access import DEVICE_KEEPS, address_of, anyone, app_of, cookie_of, device, set_cookie, staff
from kosh.api.convert import pin_result, staff_member
from kosh.api.routing import entered, reads
from kosh.api.shapes import (
    ChosenWorkplace,
    CounterSettings,
    Dish,
    Expired,
    KitchenSession,
    ManagerPin,
    Ok,
    OtherApp,
    PairedDevice,
    PairRequest,
    PairResult,
    PinResult,
    PinTry,
    Rights,
    Session,
    SignedIn,
    SignInResult,
    StaffMember,
    Table,
    Till,
    TillState,
    Wrong,
)
from kosh.core.context import Context
from kosh.core.problems import Problem, not_found
from kosh.core.redis import limit
from kosh.core.times import milliseconds, now
from kosh.identity import devices, people, pins

router = APIRouter()

SERVICE_CHARGE = 5
KITCHEN_TITLES = {"Manager", "Head chef", "Tandoor chef", "Captain", "Helper"}
# What a pairing code can be for, to work in each app.
CODES_FOR = {"counter": {"Counter"}, "kitchen": {"Kitchen", "Captain"}}


# ---------- which device this is
@router.get("/device")
async def get_device(request: Request, response: Response) -> PairedDevice | None:
    try:
        async with entered(request, device) as context:
            if context.device is None:
                return None
            app = app_of(request)
            set_cookie(response, request, cookie_of(app), request.cookies[cookie_of(app)], DEVICE_KEEPS)
            return PairedDevice(id=context.device, name=request.state.device_name)
    except Problem as problem:
        if problem.code == "not-paired":
            return None
        raise


@router.post("/device/pair")
async def pair_device(request: Request, response: Response, body: PairRequest) -> PairResult:
    app = app_of(request)
    await limit(f"pairing:{address_of(request)}", 10, 3600, "Too many codes were tried here. Wait an hour.")
    async with entered(request, anyone) as context:
        pairing = await devices.enter_pairing(context, body.code)
        if pairing is None:
            return Wrong()
        if pairing.expires_at <= now():
            return Expired()
        if pairing.app not in CODES_FOR.get(app, set()):
            return OtherApp(app=pairing.app)
        key = await devices.pair(context, pairing, body.type)
        context.changed("devices", "setup")
    set_cookie(response, request, cookie_of(app), key, DEVICE_KEEPS)
    return Ok()


# ---------- the till
@router.get("/till")
@reads(device)
async def get_till(context: Context) -> Till:
    row = await restaurants.details(context, _outlet(context))
    name = await context.tx.value("select name from identity.devices where id = :id", id=context.device)
    return Till(restaurant=row.name, outlet=row.outlet, name=name, city=row.city, gstin=row.gstin)


@router.get("/till/people")
@reads(device)
async def get_till_people(context: Context) -> list[StaffMember]:
    return [staff_member(row) for row in await people.people_at(context, _outlet(context), "bill.make")]


@router.get("/till/session")
@reads(device)
async def get_till_session(context: Context) -> TillState:
    """Whoever signed in last stays at the till. Only the window where they typed their PIN is open."""
    row = await pins.last_signed_in(context)
    if row is None:
        return TillState(status="signed-out", session=None)
    is_open = context.person == row.id
    return TillState(status="signed-in" if is_open else "locked", session=_session(staff_member(row)))


@router.post("/till/session")
async def sign_in_at_till(request: Request, body: PinTry) -> SignInResult:
    return await _sign_in(request, body, right="bill.make")


@router.post("/till/session/lock", status_code=204)
async def lock_till(request: Request) -> None:
    await _lock(request)


@router.get("/till/settings")
@reads(staff)
async def get_till_settings(context: Context) -> CounterSettings:
    row = await restaurants.counter_settings(context, _outlet(context))
    return CounterSettings(
        ways=[way for way in ("upi", "cash", "card", "online", "later") if way in row.ways_to_pay],
        later_limit=row.later_limit if "later" in row.ways_to_pay else None,
        discount_limit=row.discount_limit,
        service_charge=SERVICE_CHARGE if row.service_charge else 0,
        sends_z_report=row.z_report_to != "",
    )


# ---------- people with a PIN
@router.get("/people/{person}/lock")
@reads(device)
async def get_locked_until(context: Context, person: UUID) -> int | None:
    return milliseconds(await pins.locked_until(context, person))


@router.post("/people/{person}/unlock")
async def unlock_person(request: Request, person: UUID, body: ManagerPin) -> PinResult:
    async with entered(request, device) as context:
        context.changed("session")
        return pin_result(await pins.unlock(context, person, body.manager, body.pin))


@router.get("/people/{person}/rights")
@reads(staff)
async def get_person_rights(context: Context, person: UUID) -> Rights:
    rights = await people.rights_of(context, person)
    return Rights(
        bill="bill.make" in rights,
        small_discount="bill.discount" in rights,
        large_discount=rights.get("bill.discount") is False,
        close_day="day.close" in rights,
        mark_ready="dish.ready" in rights,
        mark_out="dish.out" in rights,
    )


# ---------- the kitchen screen and the captains' phones
@router.get("/kitchen/people")
@reads(device)
async def get_kitchen_people(context: Context) -> list[StaffMember]:
    return [
        staff_member(row) for row in await people.people_at(context, _outlet(context)) if row.title in KITCHEN_TITLES
    ]


@router.get("/kitchen/session")
async def get_kitchen_session(request: Request) -> KitchenSession | None:
    async with entered(request, device) as context:
        row = await pins.session_at(context, request.state.session) if request.state.session else None
        return KitchenSession(staff=staff_member(row), workplace=row.workplace) if row else None


@router.post("/kitchen/session")
async def sign_in_to_kitchen(request: Request, body: PinTry) -> SignInResult:
    return await _sign_in(request, body, titles=KITCHEN_TITLES)


@router.put("/kitchen/session/workplace", status_code=204)
async def choose_workplace(request: Request, body: ChosenWorkplace) -> None:
    async with entered(request, staff) as context:
        await pins.choose_workplace(context, request.state.session, body.workplace)


@router.delete("/kitchen/session", status_code=204)
async def sign_out_of_kitchen(request: Request) -> None:
    await _lock(request)


# ---------- menu and tables
@router.get("/menu")
@reads(staff)
async def get_menu(context: Context) -> list[Dish]:
    outlet = _outlet(context)
    details = await restaurants.details(context, outlet)
    rows = await menu.sold_now(context, outlet, details.time_zone, with_gst=restaurants.charges_gst(details))
    return [
        Dish(
            code=row.code, letters=row.letters, name=row.name, category=row.category, gst=row.gst / 100, food=row.food,
            price=row.sizes[0]["price"] if row.sizes else row.price, station=row.station, popular=row.is_popular,
            out_since=milliseconds(row.out_since), out_until=milliseconds(row.out_until), sizes=row.sizes,
            add_ons=row.add_ons,
        )
        for row in rows
    ]  # fmt: skip


@router.get("/tables")
@reads(staff)
async def get_tables(context: Context) -> list[Table]:
    rows = await floor.tables(context, _outlet(context))
    return [Table(id=row.name, area=row.area, seats=row.seats) for row in rows]


# ---------- shared by the till and the kitchen
async def _sign_in(
    request: Request, body: PinTry, *, right: str | None = None, titles: set[str] | None = None
) -> SignInResult:
    """Not a command that can be repeated: each request counts as one try."""
    async with entered(request, device) as context:
        here = await people.people_at(context, _outlet(context), right)
        row = next((each for each in here if each.id == body.person and (titles is None or each.title in titles)), None)
        if row is None:
            raise not_found("This person")
        result = pin_result(await pins.check(context, body.person, body.pin))
        if not isinstance(result, Ok):
            return result
        key = await pins.sign_in(context, body.person)
        context.changed("session")
        return SignedIn(session=_session(staff_member(row)), key=key)


async def _lock(request: Request) -> None:
    async with entered(request, device) as context:
        if request.state.session:
            await pins.lock_window(context, request.state.session)


def _session(member: StaffMember) -> Session:
    return Session(staff=member, open_bills=0)  # Bills come in phase 2.


def _outlet(context: Context) -> UUID:
    if context.outlet is None:
        raise RuntimeError("A device always belongs to an outlet")
    return context.outlet
