"""Pairing a device, and staff who sign in with a PIN."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, Response
from sqlalchemy import Row

from kosh import customers, floor, menu, orders, restaurants
from kosh.api.access import DEVICE_KEEPS, address_of, anyone, app_of, cookie_of, device, set_cookie, staff
from kosh.api.convert import dish, pin_result, rights_shape, staff_member
from kosh.api.routing import entered, reads
from kosh.api.shapes import (
    ChosenWorkplace,
    CounterSettings,
    Dish,
    Expired,
    KitchenSession,
    ManagerPin,
    NewPin,
    Ok,
    OtherApp,
    PairedDevice,
    PairRequest,
    PairResult,
    PinResult,
    PinTry,
    Points,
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
from kosh.core.redis import limit, not_counted
from kosh.core.times import milliseconds, now
from kosh.counter import SERVICE_CHARGE, team
from kosh.identity import devices, people, pins

router = APIRouter()

KITCHEN_TITLES = {"Manager", "Head chef", "Tandoor chef", "Captain", "Helper"}
# An owner's own role, such as "Waiter", works there too if it may do one of these.
KITCHEN_RIGHTS = ("bill.make", "dish.ready")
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
    tries = f"pairing:{address_of(request)}"
    await limit(tries, 10, 3600, "Too many codes were tried here. Wait an hour.")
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
    await not_counted(tries, 3600)
    set_cookie(response, request, cookie_of(app), key, DEVICE_KEEPS)
    return Ok()


# ---------- the till
@router.get("/till")
@reads(device)
async def get_till(context: Context) -> Till:
    row = await restaurants.details(context, context.outlet_id)
    name = await context.tx.value("select name from identity.devices where id = :id", id=context.device)
    return Till(restaurant=row.name, outlet=row.outlet, name=name, city=row.city, gstin=row.gstin)


@router.get("/till/people")
@reads(device)
async def get_till_people(context: Context) -> list[StaffMember]:
    return [staff_member(row) for row in await people.people_at(context, context.outlet_id, "bill.make")]


@router.get("/till/session")
@reads(device)
async def get_till_session(context: Context) -> TillState:
    """Whoever signed in last stays at the till. Only the window where they typed their PIN is open."""
    row = await pins.last_signed_in(context)
    if row is None:
        return TillState(status="signed-out", session=None)
    is_open = context.person == row.id
    return TillState(status="signed-in" if is_open else "locked", session=await _session(context, staff_member(row)))


@router.post("/till/session")
async def sign_in_at_till(request: Request, body: PinTry) -> SignInResult:
    return await _sign_in(request, body, right="bill.make")


@router.post("/till/session/lock", status_code=204)
async def lock_till(request: Request) -> None:
    await _lock(request)


@router.get("/till/settings")
@reads(staff)
async def get_till_settings(context: Context) -> CounterSettings:
    row, loyalty = await restaurants.counter_settings(context, context.outlet_id), await customers.loyalty(context)
    return CounterSettings(
        ways=[way for way in ("upi", "cash", "card") if way in row.ways_to_pay],
        later_limit=row.later_limit if "later" in row.ways_to_pay else None,
        discount_limit=row.discount_limit,
        service_charge=SERVICE_CHARGE if row.service_charge else 0,
        # The report is only written down until WhatsApp has an approved text for it.
        sends_z_report=False,
        points=Points(
            paise_for_point=loyalty.paise_for_point, per_rupee=loyalty.points_for_rupee, least=loyalty.least_points
        )
        if loyalty.is_on
        else None,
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


@router.post("/people/own-pin")
async def change_own_pin(request: Request, body: NewPin) -> PinResult:
    """Not a command that can be repeated: each request counts as one try with the old PIN."""
    async with entered(request, staff) as context:
        context.changed("session", "staff")
        return pin_result(await people.change_own_pin(context, body.old, body.new))


@router.get("/people/{person}/rights")
@reads(staff)
async def get_person_rights(context: Context, person: UUID) -> Rights:
    return rights_shape(await people.rights_of(context, person))


# ---------- the kitchen screen and the captains' phones
@router.get("/kitchen/people")
@reads(device)
async def get_kitchen_people(context: Context) -> list[StaffMember]:
    return [staff_member(row) for row in await kitchen_people(context)]


async def kitchen_people(context: Context) -> list[Row[Any]]:
    outlet = context.outlet_id
    able = {row.id for right in KITCHEN_RIGHTS for row in await people.people_at(context, outlet, right)}
    everyone = await people.people_at(context, outlet)
    return [row for row in everyone if row.title in KITCHEN_TITLES or (row.title != "Cashier" and row.id in able)]


@router.get("/kitchen/session")
async def get_kitchen_session(request: Request) -> KitchenSession | None:
    async with entered(request, device) as context:
        row = await pins.session_at(context, request.state.session) if request.state.session else None
        return KitchenSession(staff=staff_member(row), workplace=row.workplace) if row else None


@router.post("/kitchen/session")
async def sign_in_to_kitchen(request: Request, body: PinTry) -> SignInResult:
    return await _sign_in(request, body, in_kitchen=True)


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
    outlet = context.outlet_id
    details = await restaurants.details(context, outlet)
    rows = await menu.sold_now(context, outlet, details.time_zone, with_gst=restaurants.charges_gst(details))
    return [dish(row) for row in rows]


@router.get("/tables")
@reads(staff)
async def get_tables(context: Context) -> list[Table]:
    rows = await floor.tables(context, context.outlet_id)
    return [Table(id=row.name, area=row.area, seats=row.seats) for row in rows]


# ---------- shared by the till and the kitchen
async def _sign_in(
    request: Request, body: PinTry, *, right: str | None = None, in_kitchen: bool = False
) -> SignInResult:
    """Not a command that can be repeated: each request counts as one try."""
    async with entered(request, device) as context:
        here = (
            await kitchen_people(context) if in_kitchen else await people.people_at(context, context.outlet_id, right)
        )
        row = next((each for each in here if each.id == body.person), None)
        if row is None:
            raise not_found("This person")
        result = pin_result(await pins.check(context, body.person, body.pin))
        if not isinstance(result, Ok):
            return result
        key = await pins.sign_in(context, body.person)
        await team.came_in(context, body.person)
        context.changed("session")
        return SignedIn(session=await _session(context, staff_member(row)), key=key)


async def _lock(request: Request) -> None:
    async with entered(request, device) as context:
        if request.state.session:
            await pins.lock_window(context, request.state.session)


async def _session(context: Context, member: StaffMember) -> Session:
    return Session(staff=member, open_bills=len(await orders.tabs(context)))
