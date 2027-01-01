"""All look-ups that Gemini may pick, by name. Our own server runs them for the restaurant of the owner who asks."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from uuid import UUID

from kosh.assistant import queries, service
from kosh.assistant.periods import days_for
from kosh.assistant.privacy import Hidden
from kosh.assistant.queries import Asking, Found, Lookup, outlets_for
from kosh.core.context import Context
from kosh.counter import here

QUERIES: dict[str, Callable[[Asking], Awaitable[Found]]] = {
    "sales": queries.sales, "hours": queries.hours, "months": queries.months, "kinds": queries.kinds, "payments": queries.payments,
    "categories": queries.categories, "dishes": queries.dishes, "one-dish": queries.one_dish, "given-away": queries.given_away,
    "staff": queries.staff, "spending": queries.spending, "food-cost": queries.food_cost, "wastage": queries.wastage,
    "supplier-dues": queries.supplier_dues, "guests": queries.guests, "one-guest": queries.one_guest, "guests-away": queries.guests_away,
    "stock": queries.running_out, "one-item": queries.one_item, "cash": queries.money_in_the_till, "feedback": service.guests_say,
    "waiting": service.waiting, "menu": service.whole_menu, "together": service.ordered_together,
    "waitlist": service.at_the_door,
}  # fmt: skip


async def look_up(context: Context, lookup: Lookup, every: Sequence[tuple[UUID, str]], hidden: Hidden) -> Found:
    outlets = outlets_for(lookup.outlet, every, context.outlet_id)
    context = replace(context, outlet=next(iter(outlets)))
    place = await here(context)
    days = days_for(lookup.when, place.opening_day, weekday=lookup.weekday, first=lookup.first, last=lookup.last)
    return await QUERIES[lookup.what](Asking(context, place, lookup, outlets, days, hidden))
