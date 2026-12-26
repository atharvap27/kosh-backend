"""Money that comes in. The amount of a payment never changes; a confirmation by the payment company is added to it."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.database import Transaction
from kosh.core.secrets import digest, new_key
from kosh.core.times import now
from kosh.payments import gateway

METHODS = ("cash", "upi", "card", "online", "later")
type Method = Literal["cash", "upi", "card", "online", "later"]
REQUEST_WORKS_FOR = timedelta(minutes=5)


@dataclass(frozen=True)
class Proof:
    """What the cashier typed when they marked a payment by hand."""

    reference: str = ""
    card_last4: str = ""
    approval_code: str = ""


async def add(
    context: Context,
    *,
    method: Method,
    amount: int,
    day: date,
    order: UUID | None = None,
    customer: UUID | None = None,
    extra: int = 0,
    from_name: str | None = None,
    proof: Proof | None = None,
    drawer: UUID | None = None,
    approval: UUID | None = None,
    request: UUID | None = None,
    provider: str = "by-hand",
    provider_payment: str | None = None,
) -> UUID:
    """Money for a bill, or without an order money for old dues."""
    payment, proof, is_confirmed = uuid7(), proof or Proof(), provider != "by-hand"
    await context.tx.run(
        "insert into payments.payments (id, restaurant_id, outlet_id, purpose, order_id, customer_id, method, provider,"
        " provider_payment_id, request_id, amount, extra, business_day, from_name, reference, card_last4, approval_code,"
        " person_id, device_id, drawer_id, approval_id, confirmed_at, seen_at) values (:id, :restaurant, :outlet, :purpose,"
        " :order, :customer, :method, :provider, :provider_payment, :request, :amount, :extra, :day, :from_name, :reference,"
        " :card_last4, :approval_code, :person, :device, :drawer, :approval, :confirmed, :seen)",
        id=payment, restaurant=context.restaurant_id, outlet=context.outlet, purpose="bill" if order else "dues",
        order=order, customer=customer, method=method, provider=provider, provider_payment=provider_payment,
        request=request, amount=amount, extra=extra, day=day, from_name=from_name, **vars(proof), person=context.person,
        device=context.device, drawer=drawer if method == "cash" else None, approval=approval,
        confirmed=now() if is_confirmed else None, seen=None if is_confirmed else now(),
    )  # fmt: skip
    return payment


async def of_orders(context: Context, orders: Sequence[UUID]) -> dict[UUID, list[Row[Any]]]:
    """The payments of each order, oldest first. `counted` leaves out what was more than the bill needed."""
    payments: dict[UUID, list[Row[Any]]] = {order: [] for order in orders}
    for row in await context.tx.all(
        "select id, order_id, method, provider, amount - extra as counted, at, business_day, from_name, reference, card_last4"
        " from payments.payments where order_id = any(:ids) and amount > extra order by at, id",
        ids=list(orders),
    ):
        payments[row.order_id].append(row)
    return payments


async def confirmed_unseen(context: Context, order: UUID, method: str, amount: int) -> UUID | None:
    """The server records money by itself. A screen that now says "record this payment" means the same money."""
    found: UUID | None = await context.tx.value(
        "update payments.payments set seen_at = now() where id = (select id from payments.payments where order_id = :order"
        " and method = :method and amount = :amount and seen_at is null order by at limit 1) returning id",
        order=order, method=method, amount=amount,
    )  # fmt: skip
    return found


# ---------- asking for money
async def ask(
    context: Context, order: UUID, mode: Literal["upi", "card"], amount: int, note: str
) -> tuple[UUID, str, datetime]:
    """The answer is the request, the key in the link of our payment page, and when it ends."""
    request, key, expires = uuid7(), new_key(), now() + REQUEST_WORKS_FOR
    # A card is paid at the bank's own machine, which Kosh does not talk to.
    provider = gateway.name() if mode == "upi" else "none"
    their_order = await gateway.new_order(request, amount, note) if provider != "none" else None
    await context.tx.run(
        "insert into payments.payment_requests (id, restaurant_id, outlet_id, order_id, mode, amount, provider,"
        " provider_order_id, key_hash, person_id, device_id, expires_at) values (:id, :restaurant, :outlet, :order, :mode,"
        " :amount, :provider, :their_order, :key, :person, :device, :expires)",
        id=request, restaurant=context.restaurant_id, outlet=context.outlet, order=order, mode=mode, amount=amount,
        provider=provider, their_order=their_order, key=digest(key), person=context.person, device=context.device,
        expires=expires,
    )  # fmt: skip
    return request, key, expires


async def request_of(context: Context, request: UUID, *, lock: bool = False) -> Row[Any] | None:
    return await context.tx.one(
        f"select * from payments.payment_requests where id = :id{' for update' if lock else ''}",  # noqa: S608
        id=request,
    )


async def enter_by_provider(context: Context, their_order: str) -> UUID | None:
    """Razorpay does not know our restaurants. Its order ID says which one it is."""
    found: UUID | None = await context.tx.value("select payments.enter_by_provider(:order)", order=their_order)
    context.restaurant = await _entered(context) if found else None
    return found


async def enter_by_key(context: Context, key: str) -> Row[Any] | None:
    """For a guest who scanned the code of one payment."""
    found = await context.tx.value("select payments.enter_by_key(:key)", key=digest(key))
    if found is None:
        return None
    context.restaurant = await _entered(context)
    return await request_of(context, found)


async def _entered(context: Context) -> UUID:
    return UUID(await context.tx.value("select current_setting('kosh.restaurant')"))


async def waiting(tx: Transaction) -> list[tuple[UUID, UUID]]:
    """For the clock: requests, with their restaurants, that nobody heard about for a while."""
    return [(row.id, row.restaurant_id) for row in await tx.all("select * from payments.waiting_requests()")]


async def note_state(
    context: Context, request: UUID, state: Literal["waiting", "received", "declined", "expired"]
) -> None:
    await context.tx.run(
        "update payments.payment_requests set state = :state, asked_provider_at = now() where id = :id",
        id=request,
        state=state,
    )


async def marked_by_hand(context: Context, request: Row[Any]) -> UUID | None:
    """A payment that someone already marked as paid while this request was waiting."""
    found: UUID | None = await context.tx.value(
        "select id from payments.payments where order_id = :order and method = :method and amount = :amount"
        " and provider = 'by-hand' and at >= :since order by at limit 1",
        order=request.order_id, method=request.mode, amount=request.amount, since=request.created_at,
    )  # fmt: skip
    return found


async def confirm(context: Context, payment: UUID, request: Row[Any], their_payment: str) -> None:
    await context.tx.run(
        "update payments.payments set provider = :provider, provider_payment_id = :theirs, request_id = :request,"
        " confirmed_at = now() where id = :id",
        provider=request.provider, theirs=their_payment, request=request.id, id=payment,
    )  # fmt: skip


async def is_known(context: Context, their_payment: str) -> bool:
    return bool(
        await context.tx.value(
            "select exists (select from payments.payments where provider_payment_id = :id)", id=their_payment
        )
    )


# ---------- figures. Every figure about money that came in comes from here.
@dataclass(frozen=True)
class Money:
    method: str
    # On which kind of bill: finished that day, still open, finished on another day, or old dues.
    place: Literal["finished", "open", "dues"]
    provider: str
    payments: int
    amount: int


async def received_on(context: Context, outlet: UUID, day: date) -> list[Money]:
    """What came in on a day. Money for bills that are finished later counts here, and their sale counts there."""
    rows = await context.tx.all(
        "select p.method, p.provider, case when p.purpose = 'dues' then 'dues'"
        " when exists (select from billing.bills b where b.order_id = p.order_id and b.business_day <= :day"
        "   and b.state in ('paid', 'on-account', 'unpaid')) then 'finished' else 'open' end as place,"
        " count(*) as payments, sum(p.amount - p.extra)::bigint as amount"
        " from payments.payments p where p.outlet_id = :outlet and p.business_day = :day and p.amount > p.extra group by 1, 2, 3",
        outlet=outlet, day=day,
    )  # fmt: skip
    return [Money(row.method, row.place, row.provider, row.payments, row.amount) for row in rows]


async def received_earlier(context: Context, outlet: UUID, day: date) -> dict[str, int]:
    """Money from before this day for bills that were finished on it."""
    rows = await context.tx.all(
        "select p.method, sum(p.amount - p.extra)::bigint as amount from payments.payments p"
        " join billing.bills b on b.order_id = p.order_id and b.state in ('paid', 'on-account', 'unpaid')"
        " where b.outlet_id = :outlet and b.business_day = :day and p.business_day < :day group by 1",
        outlet=outlet, day=day,
    )  # fmt: skip
    return {row.method: row.amount for row in rows}


async def by_hand_on(context: Context, outlet: UUID, day: date) -> list[Row[Any]]:
    """UPI and card payments that only a person confirmed."""
    return list(await context.tx.all(
        "select order_id, method, amount, at, reference, card_last4, approval_code from payments.payments"
        " where outlet_id = :outlet and business_day = :day and provider = 'by-hand' and method in ('upi', 'card') order by at, id",
        outlet=outlet, day=day,
    ))  # fmt: skip


async def cash_in_drawer(context: Context, drawer: UUID, day: date) -> int:
    amount: int = await context.tx.value(
        "select coalesce(sum(amount - extra), 0)::bigint from payments.payments"
        " where method = 'cash' and drawer_id = :drawer and business_day = :day",
        drawer=drawer, day=day,
    )  # fmt: skip
    return amount


async def drawers_on(context: Context, outlet: UUID, day: date) -> set[UUID]:
    """The tills that took cash."""
    rows = await context.tx.all(
        "select distinct drawer_id from payments.payments where outlet_id = :outlet and business_day = :day and drawer_id is not null",
        outlet=outlet, day=day,
    )  # fmt: skip
    return {row.drawer_id for row in rows}


async def cash_payment_of(context: Context, drawer: UUID, day: date, amount: int) -> UUID | None:
    """The newest bill whose cash is exactly this amount."""
    found: UUID | None = await context.tx.value(
        "select order_id from payments.payments where drawer_id = :drawer and business_day = :day and amount = :amount"
        " and order_id is not null order by at desc limit 1",
        drawer=drawer, day=day, amount=amount,
    )  # fmt: skip
    return found
