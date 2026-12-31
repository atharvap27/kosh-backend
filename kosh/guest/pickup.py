"""The pickup website: an order is prepared, paid in Razorpay Checkout or later at the counter, and then placed."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from kosh import payments
from kosh.core.context import Context
from kosh.core.problems import Problem, not_found, refused
from kosh.core.redis import limit
from kosh.counter import Here, here, online, paying
from kosh.counter.bills import Choice
from kosh.guest import Restaurant, check_takes_orders, is_same_order, new_request, no
from kosh.orders import requests
from kosh.orders.requests import Request
from kosh.payments import accounts, gateway

MOST_WAITING = 3
# Someone who took their time at the checkout may still have the first time on the screen.
SOONEST = timedelta(minutes=10)


@dataclass(frozen=True)
class Wish:
    choices: Sequence[Choice]
    note: str
    name: str
    mobile: str
    asked_for: datetime


def my_phone(context: Context) -> bytes:
    if context.phone is None:
        raise Problem(401, "no-phone", "Open the pickup page again.")
    return context.phone


async def _prepare(context: Context, wish: Wish, *, online_payment: bool) -> tuple[Request, Here]:
    outlet = await here(context)
    restaurant = await check_takes_orders(context, outlet)
    if online_payment and not restaurant.pays_online:
        raise refused("This restaurant does not take online payments.")
    _check_time(restaurant, wish.asked_for, outlet)
    await limit(f"guest-pickup:{my_phone(context).hex()}", 30, 600, "Too many tries. Wait some minutes.")
    if await requests.count_waiting(context, my_phone(context), wish.mobile) >= MOST_WAITING:
        no("too-many", "Your earlier orders are still waiting. Please call the restaurant.")
    charge = restaurant.online_charge if online_payment else 0
    request = await new_request(context, outlet, "website", wish.choices, wish.note, charge=charge)
    request.guest_key_hash, request.asked_for = my_phone(context), wish.asked_for
    request.customer_name, request.mobile, request.prepaid = wish.name, wish.mobile, online_payment
    return request, outlet


def _check_time(restaurant: Restaurant, wanted: datetime, outlet: Here) -> None:
    times = restaurant.pickup.times
    is_just_gone = bool(times) and wanted < times[0] and wanted >= max(outlet.at, restaurant.pickup.opens) + SOONEST
    if wanted not in times and not is_just_gone:
        no("time-gone", "This pickup time is over. Choose another one.")


async def draft(context: Context, wish: Wish) -> str:
    """Before the guest pays. The answer is the number. The counter sees nothing until the money is there."""
    request, _ = await _prepare(context, wish, online_payment=True)
    if request.total == 0:
        raise refused("There is nothing to pay.")
    for old in await requests.drafts_of(context, my_phone(context)):
        if is_same_order(old, request):
            return old.number
        old.state = "dropped"
        await requests.save(context, old)
    request.state = "draft"
    return (await requests.add(context, request)).number


async def order(context: Context, wish: Wish) -> str:
    """Paid at pickup."""
    request, outlet = await _prepare(context, wish, online_payment=False)
    for old in await requests.drafts_of(context, my_phone(context)):
        old.state = "dropped"
        await requests.save(context, old)
    await online.place(context, request, outlet)
    return (await requests.add(context, request)).number


# ---------- paying
@dataclass(frozen=True)
class Asked:
    request: UUID
    # Our own test payment page, for a second device or the stand-in.
    link: str
    expires: datetime
    their_order: str
    amount: int
    # Of the account that gets the money. Empty with the stand-in.
    key_id: str


async def ask_for_money(context: Context, number: str) -> Asked:
    await limit(f"guest-pay:{my_phone(context).hex()}", 20, 600, "Too many tries. Wait some minutes.")
    request = await requests.by_phone(context, my_phone(context), number, lock=True)
    if request is None:
        raise not_found("This order")
    if request.state != "draft":
        raise refused("This order is already placed.")
    asked = await payments.ask(context, None, "upi", request.total, f"Order {number}", request.id)
    if asked.key is None or asked.their_order is None:
        raise refused("This restaurant does not take online payments.")
    return Asked(asked.request, f"/api/pay/{asked.key}", asked.expires, asked.their_order, request.total, asked.key_id)


async def state_of(context: Context, payment_request: UUID, *, at_once: bool = False) -> str:
    row = await payments.request_of(context, payment_request)
    # Without a lock: the job that looks at payments locks the payment first, and both would wait for each other.
    if (
        not row
        or not row.order_request_id
        or not await requests.is_from(context, row.order_request_id, my_phone(context))
    ):
        raise not_found("This payment")
    return await paying.state_of(context, payment_request, at_once=at_once)


async def checked_out(context: Context, payment_request: UUID, their_payment: str, signature: str) -> str:
    """Razorpay Checkout told the browser that it is done. First its signature, then Razorpay itself has to agree."""
    row = await payments.request_of(context, payment_request)
    account = await accounts.of_request(context, row) if row else None
    if not row or not account or not gateway.is_signed(account, row.provider_order_id, their_payment, signature):
        raise Problem(400, "wrong-signature", "This did not come from Razorpay.")
    return await state_of(context, payment_request, at_once=True)


# ---------- following
async def mine(context: Context) -> list[Request]:
    """Newest first. Without orders that the guest never paid for."""
    return await requests.of_phone(context, context.phone) if context.phone else []


async def one(context: Context, number: str) -> Request | None:
    request = await requests.by_phone(context, context.phone, number) if context.phone else None
    return request if request and request.state not in ("draft", "dropped") else None
