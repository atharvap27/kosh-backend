"""The Razorpay account of a restaurant. Guests pay straight into it, so Kosh never holds their money."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

import structlog
from sqlalchemy import Row

from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import refused
from kosh.core.redis import limit
from kosh.core.secrets import seal, unseal
from kosh.payments import gateway
from kosh.payments.gateway import Account
from kosh.settings import get_settings

log = structlog.get_logger("kosh")
STAND_IN = Account("simulated")


@dataclass(frozen=True)
class Connected:
    key_id: str
    at: datetime


async def connected(context: Context) -> Connected | None:
    """The account that the owner connected, for Settings. Without its secret."""
    row = await _open(context)
    return Connected(row.key_id, row.connected_at) if row else None


async def current(context: Context) -> Account | None:
    """What a guest pays into now. None if the restaurant has only its UPI ID, or nothing."""
    settings = get_settings()
    if settings.payments == "simulated":
        return STAND_IN
    row = await _open(context)
    if row:
        return _account(context, row)
    # The test keys of this server are for the demo restaurant. Nobody else's guests may pay into that account.
    is_demo = await context.tx.value(
        "select exists (select from restaurants.outlets where id = :id)", id=settings.pickup_outlet
    )
    return _of_server() if is_demo else None


async def of_request(context: Context, request: Row[Any]) -> Account | None:
    """The account that a payment was asked for with. None if the owner disconnected it."""
    return await _made_with(context, request.provider, request.account_id)


async def ask[Answer](
    context: Context, provider: str, account: UUID | None, question: Callable[[Account], Awaitable[Answer]]
) -> Answer:
    """Asks with the keys that a payment was made with. If those stopped working, new keys of the same account may do."""
    first = await _made_with(context, provider, account)
    for keys in dict.fromkeys((first, await current(context) if provider == "razorpay" else None)):
        if keys and keys.provider == provider:
            try:
                return await question(keys)
            except gateway.WrongKeys:
                log.warning("keys do not work", account=str(keys.id))
    raise gateway.WrongKeys("no working keys")


async def connect(context: Context, key_id: str, secret: str) -> None:
    settings = get_settings()
    if key_id.startswith("rzp_live_") and settings.sample_data_only and not settings.live_payments:
        raise refused(
            "This Kosh is only for trying out, so no real money may move. Use your test keys. They start with rzp_test_."
        )
    await limit(f"razorpay-keys:{context.restaurant_id}", 10, 3600, "Too many tries. Wait an hour.")
    account = Account("razorpay", key_id, secret, uuid7())
    if settings.payments != "simulated":
        await gateway.check(account)
    await _lock(context)
    await context.tx.run("update payments.payment_accounts set ended_at = now() where ended_at is null")
    await context.tx.run(
        "insert into payments.payment_accounts (id, restaurant_id, key_id, sealed_secret, connected_by)"
        " values (:id, :restaurant, :key_id, :secret, :by)",
        id=account.id, restaurant=context.restaurant_id, key_id=key_id, by=context.person_id,
        secret=seal(secret, "razorpay", str(context.restaurant_id), str(account.id)),
    )  # fmt: skip
    await audit.note(context, "razorpay.connected", after={"is_test": account.is_test})


async def disconnect(context: Context) -> None:
    """All secrets go, also those of older accounts."""
    await _lock(context)
    gone = await context.tx.run(
        "update payments.payment_accounts set ended_at = coalesce(ended_at, now()), sealed_secret = null"
        " where sealed_secret is not null"
    )
    if gone:
        await audit.note(context, "razorpay.disconnected")


async def _lock(context: Context) -> None:
    await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 11))", id=str(context.restaurant_id))


async def _open(context: Context) -> Row[Any] | None:
    return await context.tx.one("select * from payments.payment_accounts where ended_at is null")


async def _made_with(context: Context, provider: str, account: UUID | None) -> Account | None:
    if provider != "razorpay":
        return STAND_IN if provider == "simulated" else None
    if account is None:
        return _of_server()
    row = await context.tx.one("select * from payments.payment_accounts where id = :id", id=account)
    return _account(context, row) if row else None


def _account(context: Context, row: Row[Any]) -> Account | None:
    if row.sealed_secret is None:
        return None
    secret = unseal(row.sealed_secret, "razorpay", str(context.restaurant_id), str(row.id))
    if secret is None:
        log.error("the secret of a Razorpay account cannot be read. Did KOSH_SECRET_KEY change?", account=str(row.id))
        return None
    return Account("razorpay", row.key_id, secret, row.id)


def _of_server() -> Account | None:
    settings = get_settings()
    if not settings.razorpay_key_id or not settings.razorpay_key_secret:
        return None
    return Account("razorpay", settings.razorpay_key_id, settings.razorpay_key_secret.get_secret_value())
