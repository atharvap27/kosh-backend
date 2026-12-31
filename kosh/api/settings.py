"""Settings in the Back office, all for the owner. They are about the outlet that the owner looks at."""

from datetime import date, time
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import Response

from kosh import billing, cash, floor, kitchen, menu, messaging, restaurants
from kosh.api import settings_shapes as shape
from kosh.api import views
from kosh.api.access import owner
from kosh.api.convert import GST_ON_FOOD, gst_code, pdf
from kosh.api.routing import changes, entered, reads
from kosh.api.shapes import ConnectedRazorpay, OwnPin
from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import refused
from kosh.core.times import milliseconds
from kosh.counter import here, prints
from kosh.identity import devices, people
from kosh.payments import accounts
from kosh.printing import printers
from kosh.restaurants import settings
from kosh.settings import get_settings

router = APIRouter()


# ---------- the outlet
@router.get("/office/settings/outlet")
@reads(owner)
async def get_outlet_settings(context: Context) -> shape.OutletPage:
    outlet = context.outlet_id
    row = await restaurants.for_bills(context, outlet)
    areas, page = await floor.areas(context, outlet), await restaurants.page_of(context, outlet)
    return shape.OutletPage(
        settings=shape.OutletSettings(
            name=row.outlet or row.name, phone=row.phone, address=row.address, gstin=row.gstin, fssai=row.fssai,
            hours=[
                shape.HoursRow(days=each.days, opens=f"{each.opens:%H:%M}", closes=f"{each.closes:%H:%M}", pickup=f"{each.last_pickup:%H:%M}")
                for each in await settings.hours_rows(context, outlet)
            ],
            day_ends_at=f"{row.day_ends_at:%H:%M}" if row.day_ends_at else None, google_link=row.google_link,
        ),
        tables=sum(area.tables for area in areas), areas=len(areas),
        is_first=outlet == await restaurants.first_outlet(context), has_codes=await floor.has_codes(context, outlet),
        pickup_page=f"{get_settings().web_address}/guest/#/r/{page}" if page else None,
    )  # fmt: skip


@router.put("/office/settings/outlet", status_code=204)
@changes(owner)
async def save_outlet_settings(context: Context, body: shape.OutletChange) -> None:
    outlet = context.outlet_id
    await settings.save_outlet(
        context, outlet, time.fromisoformat(body.day_ends_at) if body.day_ends_at else None, body.google_link,
        name=body.name, phone=body.phone, address=body.address, gstin=body.gstin, fssai=body.fssai,
    )  # fmt: skip
    at = time.fromisoformat
    rows = [(row.days, at(row.opens), at(row.closes), at(row.pickup)) for row in body.hours]
    await settings.save_hours(context, outlet, rows)
    context.changed("settings", "outlets", "setup", "day")


@router.post("/office/outlets", status_code=204)
@changes(owner)
async def add_outlet(context: Context, body: shape.NewOutlet) -> None:
    """It sells the same menu at the usual prices until the owner changes them. The owner looks at it next."""
    if body.name.lower() in {name.lower() for _, name in await restaurants.outlets(context)}:
        raise refused("You have an outlet with this name.")
    await restaurants.add_outlet(context, body.id, body.name)
    await audit.note(context, "outlet.added", subject=body.id, after={"name": body.name})
    context.changed("outlets")


# ---------- the bill
@router.get("/office/settings/bill")
@reads(owner)
async def get_bill_settings(context: Context) -> shape.BillPage:
    outlet = context.outlet_id
    row = await restaurants.for_bills(context, outlet)
    last = await billing.last_finished(context, outlet)
    sample = await views.bill(context, last.order_id) if last else None
    return shape.BillPage(
        settings=shape.BillSettings(
            gst=GST_ON_FOOD[row.gst_on_food], prefix=billing.prefix_in(row.prefix, billing.financial_year((await here(context)).calendar_day)),
            paper=row.paper, rounding=row.rounding, hindi=row.hindi, upi_qr=row.upi_qr, customer=row.customer,
            service_charge=row.service_charge, kitchen_prices=row.kitchen_prices, message=row.message,
        ),
        restaurant=row.name, place=row.outlet, gstin=row.gstin, fssai=row.fssai, upi_id=row.upi_id, sample=sample,
        hindi=await menu.hindi_names(context, [line.code for line in sample.lines]) if sample else {},
    )  # fmt: skip


@router.put("/office/settings/bill", status_code=204)
@changes(owner)
async def save_bill_settings(context: Context, body: shape.BillSettings) -> None:
    await settings.save_bill(context, context.outlet_id, **body.model_dump(exclude={"gst"}))
    before = (await restaurants.details(context, context.outlet_id)).gst_on_food
    after = gst_code(body.gst)
    if before != after:
        await restaurants.save_gst(context, after)
        await menu.change_food_rate(context, before, after)
        await audit.note(context, "gst.changed", before={"food": before}, after={"food": after})
        context.changed("menu", "setup")
    context.changed("settings")


@router.get("/office/settings/bill/sample", response_class=Response)
async def get_sample_bill(request: Request) -> Response:
    """The last bill as a PDF, with the look that is saved now."""
    async with entered(request, owner) as context:
        name, content = await prints.sample_bill(context)
    return pdf(name, content)


# ---------- printers
@router.get("/office/printers")
@reads(owner)
async def get_printers(context: Context) -> shape.Printers:
    return shape.Printers(
        printers=[
            shape.NewPrinter.model_validate(dict(row._mapping))
            for row in await printers.printers(context, context.outlet_id)
        ],
        stations=await kitchen.stations(context),
    )


@router.post("/office/printers", status_code=204)
@changes(owner)
async def add_printer(context: Context, body: shape.NewPrinter) -> None:
    await printers.add(context, body.id, context.outlet_id, **body.model_dump(exclude={"id"}))
    context.changed("devices")


@router.delete("/office/printers/{printer}", status_code=204)
@changes(owner)
async def remove_printer(context: Context, printer: UUID) -> None:
    await printers.remove(context, printer, context.outlet_id)
    context.changed("devices")


@router.get("/office/printers/{printer}/test", response_class=Response)
async def get_test_print(request: Request, printer: UUID) -> Response:
    async with entered(request, owner) as context:
        name, content = await prints.test_slip(context, printer)
    return pdf(name, content)


# ---------- payments
@router.get("/office/settings/payments")
@reads(owner)
async def get_payment_settings(context: Context) -> shape.PaymentPage:
    row, account = await settings.payments(context, context.outlet_id), await accounts.current(context)
    return shape.PaymentPage(
        settings=shape.PaymentSettings(
            on={way: way in row.ways_to_pay for way in ("upi", "cash", "card", "online", "later")}, upi_id=row.upi_id,
            opening_cash=row.opening_cash, online_charge=row.online_charge / 100, later_limit=row.later_limit,
            discount_limit=row.discount_limit, z_report_to=row.z_report_to, accountant=row.accountant_mobile,
        ),
        has_pin=await people.has_pin(context, context.person_id), online=account.provider if account else "none",
        is_test=account is None or account.is_test, razorpay=await connected_razorpay(context),
    )  # fmt: skip


@router.put("/office/settings/payments", status_code=204)
@changes(owner)
async def save_payment_settings(context: Context, body: shape.PaymentSettings) -> None:
    ways = [way for way, is_on in body.on.items() if is_on]
    before = await settings.payments(context, context.outlet_id)
    if "online" in ways and "online" not in before.ways_to_pay and await accounts.current(context) is None:
        raise refused("Connect your Razorpay account first, so that guests can pay online.")
    await settings.save_payments(
        context, context.outlet_id, ways_to_pay=ways, upi_id=body.upi_id, opening_cash=body.opening_cash,
        online_charge=round(body.online_charge * 100), later_limit=body.later_limit, discount_limit=body.discount_limit,
        z_report_to=body.z_report_to, accountant_mobile=body.accountant,
    )  # fmt: skip
    if body.opening_cash != before.opening_cash:
        # Also right for today, unless someone is counting the drawer already.
        await cash.change_opening(context, context.outlet_id, body.opening_cash)
    context.changed("settings", "day")


async def connected_razorpay(context: Context) -> ConnectedRazorpay | None:
    found = await accounts.connected(context)
    return ConnectedRazorpay(key_id=found.key_id, connected_at=milliseconds(found.at)) if found else None


@router.put("/office/razorpay", status_code=204)
@changes(owner)
async def connect_razorpay(context: Context, body: shape.RazorpayKeys) -> None:
    """Razorpay says first whether the keys work. For all outlets, because the money of a restaurant goes to one account."""
    await accounts.connect(context, body.key_id, body.secret.get_secret_value())
    context.changed("settings", "setup")


@router.delete("/office/razorpay", status_code=204)
@changes(owner)
async def disconnect_razorpay(context: Context) -> None:
    await accounts.disconnect(context)
    context.changed("settings", "setup")


@router.put("/office/pin", status_code=204)
@changes(owner)
async def set_own_pin(context: Context, body: OwnPin) -> None:
    """Needed to void a bill. At the till it also works like a manager's PIN."""
    await people.set_pin(context, context.person_id, body.pin)
    context.changed("settings", "staff", "session")


# ---------- the plan
@router.get("/office/plan")
@reads(owner)
async def get_plan(context: Context) -> shape.Plan:
    row, since = await settings.plan(context, context.outlet_id), (await here(context)).calendar_day.replace(day=1)
    used = await _used(context, since)
    names = {
        "messages": "WhatsApp messages",
        "questions": "Ask Kosh questions",
        "posters": "Posters made",
        "devices": "Devices",
    }
    return shape.Plan(
        name=row.name, outlets=row.outlets, price=row.price,
        usage=[shape.Usage(name=name, used=used.get(key, 0), limit=row.contents[key]) for key, name in names.items()],
    )  # fmt: skip


async def _used(context: Context, since: date) -> dict[str, int]:
    """Ask Kosh and posters come later, so nobody has used them."""
    return {
        "messages": await messaging.written_since(context, since),
        "devices": len(await devices.devices_at(context, context.outlet_id)),
    }


@router.put("/office/plan", status_code=204)
@changes(owner)
async def change_plan(context: Context, body: shape.ChosenPlan) -> None:
    await settings.change_plan(context, body.name)
    context.changed("settings")
