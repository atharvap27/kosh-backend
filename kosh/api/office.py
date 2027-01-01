"""The Back office: owners sign in with a code, and set up their restaurant, devices, roles and staff."""

from uuid import UUID

from fastapi import APIRouter, Request, Response

from kosh import customers, floor, kitchen, menu, promote, restaurants
from kosh.ai import ideas
from kosh.api.access import CODE_COOKIE, MONTH, address_of, anyone, cookie_of, may, office, owner, set_cookie
from kosh.api.bill_shapes import Decision, WaitingApproval
from kosh.api.convert import GST_ON_FOOD, gst_code, pairing_code
from kosh.api.routing import changes, database_of, entered, reads
from kosh.api.settings import connected_razorpay
from kosh.api.shapes import (
    ChosenOutlet,
    CodeResult,
    Expired,
    MobileNumber,
    NewDish,
    OfficeDevice,
    Ok,
    Outlet,
    Outlets,
    Owner,
    PairingCode,
    PairingFor,
    Permission,
    QrCodeRequest,
    Registration,
    RestaurantDetails,
    Roles,
    SavedSetupPayments,
    SectionCounts,
    SentCode,
    Setup,
    SetupArea,
    SetupDevice,
    SetupDish,
    SetupPayments,
    SetupPerson,
    SetupStep,
    TableCode,
    TypedCode,
    WrongTry,
)
from kosh.api.views import waiting_approvals
from kosh.billing import figures
from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import Problem, not_found
from kosh.core.secrets import new_key
from kosh.core.times import milliseconds, now
from kosh.counter import here, store, team
from kosh.identity import approvals, codes, devices, owners, people
from kosh.identity.codes import NewOwner
from kosh.restaurants import settings
from kosh.settings import get_settings

router = APIRouter()

ONLINE_WITHIN = 90 * 1000


# ---------- what the till asks
@router.get("/office/approvals")
@reads(office)
async def get_waiting_approvals(context: Context) -> list[WaitingApproval]:
    return await waiting_approvals(context)


@router.post("/office/approvals/{request_id}/answer", status_code=204)
@changes(office)
async def answer_question(context: Context, request_id: UUID, body: Decision) -> None:
    await approvals.decide(context, request_id, agreed=body.agreed)


# ---------- signing in
@router.get("/office/session")
async def get_owner(request: Request) -> Owner | None:
    try:
        async with entered(request, office) as context:
            name, mobile = await owners.name_and_mobile(context)
            is_owner = context.is_owner
            outlet = await restaurants.first_outlet(context) if is_owner else context.outlet_id
            details = await restaurants.details(context, outlet)
            done = await restaurants.steps_done(context)
            return Owner(
                name=name, mobile=mobile, restaurant=details.name, outlet=details.outlet,
                # Setting up is the owner's work.
                steps_left=[step for step in restaurants.SETUP_STEPS if is_owner and step not in done],
                role="Owner" if is_owner else "Manager",
                rights=list(await people.rights_of(context, context.person_id)),
            )  # fmt: skip
    except Problem as problem:
        if problem.code == "signed-out":
            return None
        raise


@router.post("/office/codes")
async def send_code(request: Request, response: Response, body: MobileNumber) -> bool:
    """False if no restaurant uses this number."""
    await codes.may_ask(address_of(request))
    async with entered(request, anyone) as context:
        found = await owners.restaurant_of(context, body.mobile)
        if found is None or found[1] is None:
            return False
        browser = new_key()
        asked = await codes.ask(context, body.mobile, browser)
    await _sent(request, response, browser, asked)
    return True


@router.post("/office/registrations")
async def register(request: Request, response: Response, body: Registration) -> bool:
    """False if the number is taken. The restaurant is only made once the code is right."""
    await codes.may_ask(address_of(request))
    async with entered(request, anyone) as context:
        found = await owners.restaurant_of(context, body.mobile)
        if found and found[1]:
            return False
        browser = new_key()
        new = NewOwner(owner=body.owner, restaurant=body.restaurant, city=body.city)
        asked = await codes.ask(context, body.mobile, browser, new)
    await _sent(request, response, browser, asked)
    return True


@router.get("/office/codes/current")
async def get_sent_code(request: Request) -> SentCode | None:
    """The code on its way to this browser's owner, or null if none was asked for."""
    async with entered(request, anyone) as context:
        sent = await codes.on_its_way(context, request.cookies.get(CODE_COOKIE, ""))
        if sent is None:
            return None
        is_stand_in = get_settings().messages == "console"
        return SentCode(mobile=sent[0], resend_at=milliseconds(sent[1]), is_stand_in=is_stand_in)


@router.post("/office/codes/current/again", status_code=204)
async def send_code_again(request: Request, response: Response) -> None:
    await codes.may_ask(address_of(request))
    browser = request.cookies.get(CODE_COOKIE, "")
    async with entered(request, anyone) as context:
        asked = await codes.ask_again(context, browser)
    if asked:
        await _sent(request, response, browser, asked)


async def _sent(request: Request, response: Response, browser: str, asked: codes.Asked) -> None:
    await codes.wait_until_sent(database_of(request), asked)
    set_cookie(response, request, CODE_COOKIE, browser, codes.WORKS_FOR_MINUTES * 60)


@router.post("/office/session")
async def check_code(request: Request, response: Response, body: TypedCode) -> CodeResult:
    """Each request counts as one try, so it is not a command that can be repeated."""
    async with entered(request, anyone) as context:
        checked = await codes.check(context, request.cookies.get(CODE_COOKIE, ""), body.code)
        if checked.status == "expired":
            return Expired()
        if checked.status == "wrong":
            return WrongTry(tries_left=checked.tries_left)
        found = await owners.restaurant_of(context, checked.mobile)
        user, restaurant = found or (None, None)
        if restaurant:
            await context.tx.enter_restaurant(restaurant)
            context.restaurant = restaurant
        elif checked.registration:
            await _new_restaurant(context, checked.mobile, checked.registration, user)
        else:
            return Expired()
        user = user or context.user
        if user is None:
            raise RuntimeError("Nobody to sign in")
        key = await owners.open_session(context, user, await restaurants.first_outlet(context))
        context.changed("session")
    set_cookie(response, request, cookie_of("office"), key, MONTH)
    response.delete_cookie(CODE_COOKIE, path="/api")
    return Ok()


async def _new_restaurant(context: Context, mobile: str, new: NewOwner, user: UUID | None) -> None:
    await restaurants.create(context, new.restaurant, new.city)
    context.user = await owners.add_owner(context, new.owner, mobile, user)
    await people.add_usual_roles(context)
    await menu.add_usual_taxes(context)
    await kitchen.add_usual_stations(context)
    await audit.note(context, "restaurant.registered", subject=context.restaurant)


@router.delete("/office/session", status_code=204)
async def sign_out_owner(request: Request, response: Response) -> None:
    try:
        async with entered(request, office) as context:
            await owners.end_session(context, request.state.session)
    except Problem as problem:
        if problem.code != "signed-out":
            raise
    response.delete_cookie(cookie_of("office"), path="/api")


# ---------- setting up
@router.get("/setup")
@reads(owner)
async def get_setup(context: Context) -> Setup:
    outlet = await restaurants.first_outlet(context)
    row = await restaurants.details(context, outlet)
    return Setup(
        city=row.city,
        done=await restaurants.steps_done(context),
        details=RestaurantDetails(
            name=row.name, outlet=row.outlet, gstin=row.gstin, no_gstin=row.without_gstin, fssai=row.fssai,
            address=row.address, gst_on_food=GST_ON_FOOD[row.gst_on_food], phone=row.phone,
        ),
        dishes=[
            SetupDish(id=dish.id, name=dish.name, category=dish.category, price=dish.price, food=dish.food)
            for dish in await menu.dishes(context)
        ],
        areas=[SetupArea(**area._asdict() | {"seats": list(area.seats)}) for area in await floor.areas(context, outlet)],
        devices=[
            SetupDevice(
                id=each.id, name=each.name, detail=f"{each.type}, {each.app.lower()}", kind="screen", status="connected"
            )
            for each in await devices.devices_at(context, outlet)
        ],
        staff=[
            SetupPerson(id=each.id, name=each.name, role=each.title, mobile=each.mobile)
            for each in await people.people_at(context, outlet)
        ],
        payments=SavedSetupPayments(
            upi_id=(await settings.payments(context, outlet)).upi_id, google_link=(await restaurants.for_bills(context, outlet)).google_link,
            razorpay=await connected_razorpay(context),
        ),
    )  # fmt: skip


@router.put("/setup/payments", status_code=204)
@changes(owner)
async def save_setup_payments(context: Context, body: SetupPayments) -> None:
    outlet = await restaurants.first_outlet(context)
    await settings.save_first_payments(context, outlet, body.upi_id, body.google_link)
    context.changed("setup", "settings", "outlets", "day")


@router.post("/setup/steps/{step}", status_code=204)
@changes(owner)
async def finish_step(context: Context, step: SetupStep) -> None:
    await restaurants.finish_step(context, step)
    context.changed("setup")


@router.put("/setup/details", status_code=204)
@changes(owner)
async def save_details(context: Context, body: RestaurantDetails) -> None:
    outlet = await restaurants.first_outlet(context)
    before = (await restaurants.details(context, outlet)).gst_on_food
    after = gst_code(body.gst_on_food)
    await restaurants.save_details(
        context, outlet, name=body.name, outlet_name=body.outlet, gstin=body.gstin, without_gstin=body.no_gstin,
        fssai=body.fssai, address=body.address, phone=body.phone, gst_on_food=after,
    )  # fmt: skip
    if before != after:
        await menu.change_food_rate(context, before, after)
        await audit.note(context, "gst.changed", before={"food": before}, after={"food": after})
    context.changed("setup", "settings", "menu", "outlets")


@router.put("/setup/areas", status_code=204)
@changes(owner)
async def save_areas(context: Context, body: list[SetupArea]) -> None:
    outlet = await restaurants.first_outlet(context)
    areas = [floor.Area(area.id, area.name, area.letter, area.tables, tuple(area.seats)) for area in body]
    await floor.save_areas(context, outlet, areas)
    context.changed("setup", "tables")


@router.post("/setup/dishes", status_code=204)
@changes(owner)
async def add_setup_dish(context: Context, body: NewDish) -> None:
    details = await restaurants.details(context, await restaurants.first_outlet(context))
    await menu.add_dish(
        context, body.id, name=body.name, category=body.category, price=body.price, food=body.food,
        gst=menu.food_rate(details.gst_on_food), station=kitchen.USUAL_STATION,
    )  # fmt: skip
    context.changed("setup", "menu")


@router.delete("/setup/dishes/{dish}", status_code=204)
@changes(owner)
async def remove_setup_dish(context: Context, dish: UUID) -> None:
    await menu.remove_dish(context, dish)
    context.changed("setup", "menu")


# ---------- outlets, devices and roles
@router.get("/office/outlets")
@reads(office)
async def get_outlets(context: Context) -> Outlets:
    every = [
        Outlet(id=outlet, name=name)
        for outlet, name in await restaurants.outlets(context)
        if context.is_owner or outlet == context.outlet
    ]
    current = next((outlet for outlet in every if outlet.id == context.outlet), every[0])
    context.outlet = current.id
    ends = (await here(context)).day_ends
    is_new = not await figures.has_any(context, [current.id])
    return Outlets(current=current, all=every, is_new=is_new, day_ends_at=f"{ends:%H:%M}")


@router.put("/office/outlets/chosen", status_code=204)
async def choose_outlet(request: Request, body: ChosenOutlet) -> None:
    async with entered(request, owner) as context:
        if body.id not in [outlet for outlet, _ in await restaurants.outlets(context)]:
            raise not_found("This outlet")
        await owners.look_at_outlet(context, request.state.session, body.id)


@router.get("/office/counts")
@reads(office)
async def get_section_counts(context: Context) -> SectionCounts:
    outlet = context.outlet or await restaurants.first_outlet(context)
    dishes, out = await menu.counts(context, outlet)
    staff = await people.people_at(context, outlet)
    context.outlet = outlet
    running_out = len(await store.running_out(context)) if await may(context, "stock.manage") else None
    return SectionCounts(
        dishes=dishes, dishes_out=out, staff=len(staff), customers=await customers.how_many(context), running_out=running_out,
        working=await team.working(context, [row.id for row in staff]), scheduled_posts=await promote.scheduled(context, outlet),
        ideas=await ideas.waiting(context) if context.is_owner else None,
    )  # fmt: skip


@router.get("/office/devices")
@reads(owner)
async def get_devices(context: Context) -> list[OfficeDevice]:
    outlet = context.outlet or await restaurants.first_outlet(context)
    result = []
    for row in await devices.devices_at(context, outlet):
        last_seen = milliseconds(row.last_seen_at)
        online = last_seen > milliseconds(now()) - ONLINE_WITHIN
        result.append(
            OfficeDevice(
                id=row.id,
                name=row.name,
                type=row.type,
                app=row.app,
                last_seen=last_seen,
                online=online,
                waiting_bills=row.waiting_bills,
            )
        )
    return result


@router.delete("/office/devices/{device}", status_code=204)
@changes(owner)
async def remove_device(context: Context, device: UUID) -> None:
    await devices.remove(context, device, context.outlet or await restaurants.first_outlet(context))
    context.changed("devices", "setup")


@router.get("/pairing-code")
@reads(owner)
async def get_pairing_code(context: Context) -> PairingCode | None:
    saved = await devices.pairing_code(context, context.outlet or await restaurants.first_outlet(context))
    return pairing_code(saved) if saved else None


@router.post("/pairing-code")
@changes(owner)
async def new_pairing_code(context: Context) -> PairingCode:
    outlet = context.outlet or await restaurants.first_outlet(context)
    context.changed("devices")
    return pairing_code(await devices.new_pairing_code(context, outlet))


@router.put("/pairing-code/app", status_code=204)
@changes(owner)
async def set_pairing_app(context: Context, body: PairingFor) -> None:
    await devices.set_pairing_app(context, context.outlet or await restaurants.first_outlet(context), body.app)
    context.changed("devices")


@router.get("/office/roles")
@reads(office)
async def get_roles(context: Context) -> Roles:
    roles = await people.roles(context)
    return Roles(
        names=[name for name, _ in roles],
        permissions=[
            Permission(name=name, allowed=[name in ticked for _, ticked in roles]) for name, _, _ in people.RIGHT_NAMES
        ],
    )


@router.put("/office/roles", status_code=204)
@changes(owner)
async def save_roles(context: Context, body: Roles) -> None:
    ticked = [
        (role, {line.name for line in body.permissions if index < len(line.allowed) and line.allowed[index]})
        for index, role in enumerate(body.names)
    ]
    await people.save_roles(context, ticked)
    context.changed("staff", "session")


@router.post("/tables/qr-codes")
async def get_table_qr_codes(request: Request, body: QrCodeRequest) -> list[TableCode]:
    """Asking again gives the same codes, unless new ones are wanted."""
    address = get_settings().public_url.rstrip("/") or request.headers.get("Origin", "")
    async with entered(request, owner) as context:
        outlet = await restaurants.first_outlet(context)
        made = await floor.table_codes(context, outlet, make_new=body.make_new)
        context.changed("tables")
        return [TableCode(table=table, link=f"{address}/guest/#/t/{code}") for table, code in made]
