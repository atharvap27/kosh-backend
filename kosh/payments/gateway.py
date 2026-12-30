"""The payment company. `razorpay` is Razorpay, asked with the keys of an account; `simulated` is a stand-in for tests.

Nothing here believes a browser. Money counts when Razorpay's server says so, about our order and for our amount.
"""

import hashlib
import hmac
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

import httpx
import structlog

from kosh.core.problems import Problem, refused
from kosh.settings import get_settings

log = structlog.get_logger("kosh")
ADDRESS = "https://api.razorpay.com/v1"
WAITS_FOR = 6


@dataclass(frozen=True)
class Account:
    """Whose money it is, and the keys to ask with."""

    provider: Literal["razorpay", "simulated"]
    key_id: str = ""
    secret: str = field(default="", repr=False)
    # Null for the stand-in, and for the test keys of this server.
    id: UUID | None = None

    @property
    def is_test(self) -> bool:
        return not self.key_id.startswith("rzp_live_")


@dataclass(frozen=True)
class Answer:
    state: Literal["waiting", "received", "declined"]
    their_payment: str = ""


class NotReachable(Exception):
    pass


class RefusedByCompany(NotReachable):
    """They answered, and said no."""


class WrongKeys(RefusedByCompany):
    """They do not know these keys, or not any more."""


async def check(account: Account) -> None:
    """Before the keys of a restaurant are saved. This only looks, and changes nothing there."""
    try:
        await _call(account, "GET", "/payments?count=1")
    except WrongKeys:
        raise refused("Razorpay does not know these two keys. Copy both again, or generate a new key.") from None
    except NotReachable:
        raise Problem(503, "no-gateway", "Razorpay does not answer. Try again in a minute.") from None


# What the stand-in was told, by order. Only for tests and for trying Kosh without keys.
_simulated: dict[str, Answer] = {}


def simulate(their_order: str, answer: Literal["received", "declined"]) -> None:
    _simulated[their_order] = Answer(answer, f"sim_{their_order}")


async def new_order(account: Account, request: UUID, amount: int, note: str) -> str:
    if account.provider == "simulated":
        return f"sim_{request.hex}"
    # The receipt is our own ID, so that a payment can be found from both sides. No name and no number goes out.
    content = {"amount": amount, "currency": "INR", "receipt": request.hex, "notes": {"for": note}}
    try:
        return str((await _call(account, "POST", "/orders", content))["id"])
    except NotReachable:
        raise Problem(
            503,
            "no-gateway",
            "Razorpay does not answer. Take cash, or let the guest pay another way and mark it as paid.",
        ) from None


async def look(account: Account, their_order: str, amount: int) -> Answer:
    """Asks about an order. Only a payment of exactly this amount counts."""
    if account.provider == "simulated":
        return _simulated.get(their_order, Answer("waiting"))
    payments = (await _call(account, "GET", f"/orders/{their_order}/payments"))["items"]
    for payment in payments:
        if payment["status"] == "captured" and payment["amount"] == amount and payment["order_id"] == their_order:
            return Answer("received", str(payment["id"]))
    if any(payment["status"] == "authorized" for payment in payments):
        return Answer("waiting")
    return Answer("declined" if payments and all(each["status"] == "failed" for each in payments) else "waiting")


# How far the money is on its way back. "processed" means that the bank has it.
REFUND_STATES: dict[str, Literal["accepted", "done", "failed"]] = {
    "pending": "accepted",
    "processed": "done",
    "failed": "failed",
}


async def refund(
    account: Account, their_payment: str, amount: int, key: UUID, known: str | None
) -> tuple[Literal["accepted", "done", "failed"], str]:
    """Sends the money back, or looks how far a `known` refund is. The same key gets the same refund, never a second one."""
    if account.provider == "simulated":
        return "done", f"sim_{key.hex}"
    if known:
        answer = await _call(account, "GET", f"/refunds/{known}")
    else:
        # The free kind, which takes some working days.
        content = {"amount": amount, "speed": "normal", "receipt": key.hex}
        path, once = f"/payments/{their_payment}/refund", {"X-Refund-Idempotency": key.hex}
        answer = await _call(account, "POST", path, content, once)
    if answer["payment_id"] != their_payment or answer["amount"] != amount:
        raise RefusedByCompany("the refund is about something else")
    return REFUND_STATES[answer["status"]], str(answer["id"])


def is_signed(account: Account, their_order: str, their_payment: str, signature: str) -> bool:
    """Razorpay Checkout signs what it tells the browser with the secret of the account."""
    if not account.secret:
        return False
    text = f"{their_order}|{their_payment}".encode()
    expected = hmac.new(account.secret.encode(), text, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


async def _call(
    account: Account, method: str, path: str, content: dict[str, Any] | None = None, headers: dict[str, str] | None = None
) -> Any:  # fmt: skip
    try:
        async with httpx.AsyncClient(timeout=WAITS_FOR, auth=(account.key_id, account.secret)) as client:
            answer = await client.request(method, ADDRESS + path, json=content, headers=headers)
    except httpx.HTTPError as error:
        log.warning("Razorpay cannot be reached", reason=type(error).__name__)
        raise NotReachable from error
    if answer.status_code == 401:
        raise WrongKeys("status 401")
    if answer.is_error:
        log.error("Razorpay refused", status=answer.status_code, path=path.split("/")[1].split("?")[0])
        # 409 is our own request from just before, which still runs.
        is_no = answer.is_client_error and answer.status_code not in (409, 429)
        raise RefusedByCompany(f"status {answer.status_code}") if is_no else NotReachable
    return answer.json()


def is_from_razorpay(body: bytes, signature: str) -> bool:
    """The signature is made from the raw message and a secret that only Razorpay and we have."""
    secret = get_settings().razorpay_webhook_secret
    if secret is None:
        return False
    expected = hmac.new(secret.get_secret_value().encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())
