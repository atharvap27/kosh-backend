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
from kosh.payments import accounts, gateway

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
    order_request: UUID | None = None,
    customer: UUID | None = None,
    extra: int = 0,
    tip: int = 0,
    from_name: str | None = None,
    proof: Proof | None = None,
    drawer: UUID | None = None,
    approval: UUID | None = None,
    request: UUID | None = None,
    provider: str = "by-hand",
    provider_payment: str | None = None,
) -> UUID:
    """Money for a bill, for an order that the counter has not accepted yet, or for old dues.
    `amount` is all that the guest paid. `extra` is what the bill did not need, and `tip` is for the captain."""
    payment, proof = uuid7(), proof or Proof()
    await context.tx.run(
        "insert into payments.payments (id, restaurant_id, outlet_id, purpose, order_id, order_request_id, customer_id, method, provider,"
        " provider_payment_id, request_id, amount, extra, tip, business_day, from_name, reference, card_last4, approval_code,"
        " person_id, device_id, drawer_id, approval_id, confirmed_at) values (:id, :restaurant, :outlet, :purpose,"
        " :order, :order_request, :customer, :method, :provider, :provider_payment, :request, :amount, :extra, :tip, :day, :from_name, :reference,"
        " :card_last4, :approval_code, :person, :device, :drawer, :approval, :confirmed)",
        id=payment, restaurant=context.restaurant_id, outlet=context.outlet, purpose="bill" if order or order_request else "dues",
        order=order, order_request=order_request, customer=customer, method=method, provider=provider, provider_payment=provider_payment,
        request=request, amount=amount, extra=extra, tip=tip, day=day, from_name=from_name, **vars(proof), person=context.person,
        device=context.device, drawer=drawer if method == "cash" else None, approval=approval,
        confirmed=now() if provider != "by-hand" else None,
    )  # fmt: skip
    return payment


async def give_order(context: Context, order_request: UUID, order: UUID | None) -> None:
    """The counter accepted an order that was paid before, so its money belongs to a bill now. None takes that back."""
    await context.tx.run(
        "update payments.payments p set order_id = :order where order_request_id = :request"
        " and not exists (select from payments.refunds r where r.payment_id = p.id)",
        order=order, request=order_request,
    )  # fmt: skip


async def of_order_request(context: Context, order_request: UUID) -> UUID | None:
    """The payment that this order was placed with."""
    found: UUID | None = await context.tx.value(
        "select id from payments.payments where order_request_id = :request order by at, id limit 1",
        request=order_request,
    )
    return found


async def of_orders(context: Context, orders: Sequence[UUID]) -> dict[UUID, list[Row[Any]]]:
    """The payments of each order, oldest first. `counted` is only what the bill needed."""
    payments: dict[UUID, list[Row[Any]]] = {order: [] for order in orders}
    for row in await context.tx.all(
        "select id, order_id, method, provider, amount - extra - tip as counted, tip, at, business_day, from_name, reference, card_last4"
        " from payments.payments where order_id = any(:ids) and amount > extra order by at, id",
        ids=list(orders),
    ):
        payments[row.order_id].append(row)
    return payments


# ---------- asking for money
@dataclass(frozen=True)
class Asked:
    request: UUID
    # In the link of our payment page. None if no payment company takes this money.
    key: str | None
    expires: datetime
    # What Razorpay Checkout needs in the browser.
    their_order: str | None
    key_id: str


async def ask(
    context: Context,
    order: UUID | None,
    mode: Literal["upi", "card"],
    amount: int,
    note: str,
    order_request: UUID | None = None,
    tip: int = 0,
) -> Asked:
    """`amount` is all that the guest pays, with the tip."""
    request, key, expires = uuid7(), new_key(), now() + REQUEST_WORKS_FOR
    # A card is paid at the bank's own machine, which Kosh does not talk to.
    account = await accounts.current(context) if mode == "upi" else None
    their_order = await gateway.new_order(account, request, amount, note) if account else None
    await context.tx.run(
        "insert into payments.payment_requests (id, restaurant_id, outlet_id, order_id, order_request_id, mode, amount, tip, provider, account_id,"
        " provider_order_id, key_hash, person_id, device_id, expires_at) values (:id, :restaurant, :outlet, :order, :order_request, :mode,"
        " :amount, :tip, :provider, :account, :their_order, :key, :person, :device, :expires)",
        id=request, restaurant=context.restaurant_id, outlet=context.outlet, order=order, order_request=order_request,
        mode=mode, amount=amount, tip=tip, provider=account.provider if account else "none", account=account and account.id,
        their_order=their_order, key=digest(key), person=context.person, device=context.device,
        expires=expires,
    )  # fmt: skip
    return Asked(request, key if account else None, expires, their_order, account.key_id if account else "")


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


async def is_answered(context: Context, request: UUID, order: UUID) -> bool:
    """Whether money for this request is on the bill already, confirmed or marked by hand."""
    return bool(
        await context.tx.value(
            "select exists (select from payments.payments where order_id = :order and request_id = :request)",
            order=order,
            request=request,
        )
    )


async def marked_by_hand(context: Context, request: Row[Any]) -> UUID | None:
    """A payment that someone already marked as paid while this request was waiting."""
    found: UUID | None = await context.tx.value(
        "select id from payments.payments where order_id = :order and method = :method and amount = :amount"
        " and provider = 'by-hand' and at >= :since order by request_id is distinct from :request, at limit 1",
        order=request.order_id, method=request.mode, amount=request.amount, since=request.created_at, request=request.id,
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
    """What came in on a day, without tips. Money for bills that are finished later counts here, and their sale counts there.
    Money for an order that nobody accepted is not the restaurant's, so it is left out."""
    rows = await context.tx.all(
        "select p.method, p.provider, case when p.purpose = 'dues' then 'dues'"
        " when exists (select from billing.bills b where b.order_id = p.order_id and b.business_day <= :day"
        "   and b.state in ('paid', 'on-account', 'unpaid')) then 'finished' else 'open' end as place,"
        " count(*) as payments, sum(p.amount - p.extra - p.tip)::bigint as amount"
        " from payments.payments p where p.outlet_id = :outlet and p.business_day = :day and p.amount > p.extra"
        " and (p.purpose = 'dues' or p.order_id is not null) group by 1, 2, 3",
        outlet=outlet, day=day,
    )  # fmt: skip
    return [Money(row.method, row.place, row.provider, row.payments, row.amount) for row in rows]


async def received_earlier(context: Context, outlet: UUID, day: date) -> dict[str, int]:
    """Money from before this day for bills that were finished on it."""
    rows = await context.tx.all(
        "select p.method, sum(p.amount - p.extra - p.tip)::bigint as amount from payments.payments p"
        " join billing.bills b on b.order_id = p.order_id and b.state in ('paid', 'on-account', 'unpaid')"
        " where b.outlet_id = :outlet and b.business_day = :day and p.business_day < :day group by 1",
        outlet=outlet, day=day,
    )  # fmt: skip
    return {row.method: row.amount for row in rows}


async def went_back_on(context: Context, outlet: UUID, day: date) -> dict[str, int]:
    """Money for credit notes, by how it went back. Bills that came off an account count as "later"."""
    rows = await context.tx.all(
        "select method, sum(amount)::bigint as amount from payments.refunds where outlet_id = :outlet and business_day = :day"
        " and credit_note_id is not null and state <> 'failed' group by 1",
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


async def tips_on(context: Context, outlet: UUID, day: date) -> dict[str, int]:
    """What guests gave for the captains on a day, by how they paid it. The tips of void bills went back."""
    rows = await context.tx.all(
        "select p.method, sum(p.tip)::bigint as amount from payments.payments p where p.outlet_id = :outlet and p.business_day = :day"
        " and p.tip > 0 and not exists (select from payments.refunds r where r.payment_id = p.id and r.is_tip) group by 1",
        outlet=outlet, day=day,
    )  # fmt: skip
    return {row.method: row.amount for row in rows}


async def cash_in_drawer(context: Context, drawer: UUID, day: date) -> tuple[int, int]:
    """For bills, and for the captains. Tips stay in the drawer until the pay."""
    row: Any = await context.tx.one(
        "select coalesce(sum(amount - extra - tip), 0)::bigint as bills, coalesce(sum(tip), 0)::bigint as tips from payments.payments"
        " where method = 'cash' and drawer_id = :drawer and business_day = :day",
        drawer=drawer, day=day,
    )  # fmt: skip
    return row.bills, row.tips


async def cash_given_back(context: Context, drawer: UUID, day: date) -> int:
    """Refunds that were paid out of this till."""
    amount: int = await context.tx.value(
        "select coalesce(sum(amount), 0)::bigint from payments.refunds where drawer_id = :drawer and business_day = :day",
        drawer=drawer, day=day,
    )  # fmt: skip
    return amount


async def drawers_on(context: Context, outlet: UUID, day: date) -> set[UUID]:
    """The tills that took cash, or gave some back."""
    rows = await context.tx.all(
        "select drawer_id from payments.payments where outlet_id = :outlet and business_day = :day and drawer_id is not null"
        " union select drawer_id from payments.refunds where outlet_id = :outlet and business_day = :day and drawer_id is not null",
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
