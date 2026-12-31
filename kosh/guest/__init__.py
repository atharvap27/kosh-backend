"""What guests do on their own phones, at a table or on the pickup website.

Like `counter`, it has no tables of its own. Nothing that a phone says is believed but which dishes are wanted.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, NoReturn

from sqlalchemy import Row

from kosh import menu, restaurants
from kosh.billing import sums
from kosh.core.context import Context
from kosh.core.problems import Problem
from kosh.counter import Here
from kosh.counter.bills import Choice, priced, rules_now
from kosh.customers import feedback
from kosh.orders import Line, place_line, requests
from kosh.orders.requests import Request
from kosh.payments import accounts
from kosh.restaurants import opening
from kosh.restaurants.opening import Opening, Pickup


def no(code: str, detail: str) -> NoReturn:
    """The app shows its own words for the code, in the guest's language."""
    raise Problem(409, code, detail)


@dataclass(frozen=True)
class Restaurant:
    """What the first screen needs to know."""

    details: Row[Any]
    opening: Opening
    is_open: bool
    is_paused: bool
    pays_online: bool
    # Hundredths of a percent.
    online_charge: int
    ways: list[str]
    rules: sums.Rules
    pickup: Pickup
    # How many guests rated it in public, and their average.
    rated: tuple[int, float]
    google_link: str


async def restaurant(context: Context, outlet: Here) -> Restaurant:
    settings = await restaurants.online_settings(context, outlet.outlet)
    hours = await opening.rows(context, outlet.outlet)
    now = opening.current(hours, outlet.at, outlet.opening_day, outlet.zone, "closes")
    return Restaurant(
        outlet.details, now, outlet.at >= now.opens, settings.online_paused_at is not None,
        "online" in settings.ways_to_pay and await accounts.current(context) is not None, settings.online_charge,
        [way for way in ("upi", "cash", "card") if way in settings.ways_to_pay], await rules_now(context, outlet),
        opening.pickup(hours, outlet.at, outlet.opening_day, outlet.zone), await feedback.public_average(context),
        settings.google_link,
    )  # fmt: skip


async def check_takes_orders(context: Context, outlet: Here) -> Restaurant:
    now = await restaurant(context, outlet)
    if now.is_paused:
        no("paused", "The restaurant takes no orders at the moment.")
    return now


async def new_request(
    context: Context, outlet: Here, source: requests.Source, choices: Sequence[Choice], note: str, *, charge: int = 0,
) -> Request:  # fmt: skip
    """The order at the prices of this moment, whatever total the phone shows. `charge` is for paying online."""
    lines: list[Line] = []
    for choice in choices:
        place_line(lines, await priced(context, outlet, choice, source))
    rules = await rules_now(context, outlet)
    subtotal = sum(line.unit_price * line.quantity for line in lines)
    # In whole rupees.
    online_charge = sums.divided(subtotal * charge, sums.HUNDRED_PERCENT * 100) * 100
    dishes = [sums.Priced(line.unit_price, line.quantity, line.gst_rate) for line in lines]
    return Request(
        id=requests.new_id(), outlet_id=outlet.outlet, source=source, lines=lines, rounding=rules.rounding,
        service_gst=rules.service_gst, points_for_rupee=rules.points_for_rupee, note=note, online_charge=online_charge,
        total=sums.totals(dishes, rules, online_charge=online_charge).total,
    )  # fmt: skip


async def dishes(context: Context, outlet: Here, channel: menu.Channel) -> list[Row[Any]]:
    return list(await menu.sold_now(context, outlet.outlet, outlet.zone, with_gst=outlet.charges_gst, channel=channel))


def is_same_order(one: Request, other: Request) -> bool:
    """The same dishes, person and time, so that a second tap on "Pay" goes on with the first order."""

    def look(request: Request) -> tuple[object, ...]:
        lines = [replace(line, id=request.id) for line in request.lines]
        content = [(line.dish_id, line.details, line.quantity, line.unit_price, line.gst_rate) for line in lines]
        who = request.customer_name, request.mobile, request.note, request.asked_for
        return content, who, request.online_charge, request.total

    return look(one) == look(other)
