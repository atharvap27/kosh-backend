"""Who is asking. Each app has its own cookie, and says its name, so signing in to one never mixes with another."""

from contextlib import suppress
from typing import Literal
from uuid import UUID

from fastapi import Request, Response

from kosh.api.routing import Enter
from kosh.core.context import Context
from kosh.core.problems import Problem, not_allowed, signed_out
from kosh.core.secrets import digest, is_same
from kosh.floor import visits
from kosh.guest.table import visit_over
from kosh.identity import devices, owners, people
from kosh.restaurants import enter_public, outlet_of_page
from kosh.settings import get_settings

type App = Literal["counter", "kitchen", "office", "guest"]
APPS = ("counter", "kitchen", "office", "guest")
CODE_COOKIE = "kosh_code"
VISIT_COOKIE = "kosh_visit"
PICKUP_COOKIE = "kosh_pickup"
MONTH = 30 * 24 * 3600
# Browsers keep cookies for at most 400 days. Each new visit of a device starts the time again.
DEVICE_KEEPS = 400 * 24 * 3600


def app_of(request: Request) -> App:
    """Other websites cannot send this header, so it also stops them from acting for someone who is signed in."""
    name = request.headers.get("X-Kosh-App")
    for app in APPS:
        if name == app:
            return app  # type: ignore[return-value]
    raise Problem(400, "no-app", "Open Kosh in one of its apps.")


def cookie_of(app: App) -> str:
    return f"kosh_{app}"


def set_cookie(response: Response, request: Request, name: str, value: str, seconds: int) -> None:
    is_https = request.url.scheme == "https" or get_settings().place == "online"
    response.set_cookie(name, value, max_age=seconds, path="/api", httponly=True, secure=is_https, samesite="strict")


def way_of(request: Request) -> Literal["direct", "proxy", "wrong secret"]:
    secret = get_settings().proxy_secret
    sent = request.headers.get("X-Kosh-Proxy", "")
    if not sent:
        return "direct"
    return "proxy" if secret and is_same(sent.encode(), secret.get_secret_value().encode()) else "wrong secret"


def address_of(request: Request) -> str:
    """The visitor's internet address. Only our own proxy is believed when it names someone else."""
    if way_of(request) == "proxy":
        # Vercel replaces whatever the visitor put here.
        return request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    if get_settings().place == "online":
        # Render puts the address that it saw at the end.
        return request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
    return request.client.host if request.client else ""


async def anyone(request: Request, _: Context) -> None:
    app_of(request)


async def device(request: Request, context: Context) -> None:
    """A paired device, whether or not someone is signed in on it."""
    app = app_of(request)
    key = request.cookies.get(cookie_of(app), "")
    row = await devices.enter(context, key, request.headers.get("X-Kosh-Session", "")) if key else None
    if row is None or app not in ("counter", "kitchen"):
        raise Problem(401, "not-paired", "This device is not connected to a restaurant.")
    with suppress(KeyError, ValueError):
        context.approval = UUID(request.headers["X-Kosh-Approval"])
    request.state.device_name = row.name
    request.state.session = row.session_id


async def staff(request: Request, context: Context) -> None:
    """Someone who typed their PIN in this window."""
    await device(request, context)
    if context.person is None:
        raise signed_out()


async def biller(request: Request, context: Context) -> None:
    """Whoever may take orders and bill, at the till or on a captain's phone."""
    await staff(request, context)
    await check_right(context, context.person_id, "bill.make")


async def till(request: Request, context: Context) -> None:
    await biller(request, context)
    if context.till is None:
        raise not_allowed()


async def cook(request: Request, context: Context) -> None:
    await staff(request, context)
    await check_right(context, context.person_id, "dish.ready")


async def office(request: Request, context: Context) -> None:
    """The owner, or a manager whom the owner lets in."""
    key = request.cookies.get(cookie_of("office"), "") if app_of(request) == "office" else ""
    row = await owners.enter(context, key) if key else None
    if row is None:
        raise signed_out()
    request.state.session = row.session_id
    context.is_owner = row.kind == "owner"
    if not context.is_owner:
        context.outlet = await owners.outlet_of(context, row.person_id) or row.outlet_id


def office_right(right: str) -> Enter:
    """The owner, or a manager whose role has this right."""

    async def enter(request: Request, context: Context) -> None:
        await office(request, context)
        await check_right(context, context.person_id, right)

    return enter


async def owner(request: Request, context: Context) -> None:
    await office(request, context)
    if not context.is_owner:
        raise not_allowed()


def _check_guest_app(request: Request) -> None:
    if app_of(request) != "guest":
        raise signed_out()


async def table_guest(request: Request, context: Context) -> None:
    """A phone that scanned the code on a table. Its window names the visit, so an old window at home has to scan again."""
    _check_guest_app(request)
    key = request.cookies.get(VISIT_COOKIE, "")
    visit = await visits.enter(context, key) if key else None
    if visit is None or str(visit.id) != request.headers.get("X-Kosh-Visit"):
        raise visit_over()
    context.outlet, context.visit = visit.outlet_id, visit.id


async def pickup_guest(request: Request, context: Context) -> None:
    """Anyone on the pickup page of an outlet. A phone that orders has a key, and sees its own orders only."""
    _check_guest_app(request)
    page = request.headers.get("X-Kosh-Page")
    # Without a name in the address it is the page of the demo restaurant.
    outlet = await outlet_of_page(context, page) if page else get_settings().pickup_outlet
    if outlet is None or not await enter_public(context, outlet):
        raise Problem(404, "no-pickup", "There is no pickup page with this name. Ask the restaurant for its link.")
    key = request.cookies.get(PICKUP_COOKIE)
    context.phone = digest(key) if key else None


async def guest(request: Request, context: Context) -> None:
    """At a table or on the pickup website."""
    await (table_guest if "X-Kosh-Visit" in request.headers else pickup_guest)(request, context)


async def check_right(context: Context, person: UUID, right: str) -> None:
    if right not in await people.rights_of(context, person):
        raise not_allowed()


async def may(context: Context, right: str) -> bool:
    return right in await people.rights_of(context, context.person_id)
