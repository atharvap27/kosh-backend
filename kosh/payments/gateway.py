"""The payment company. `razorpay` is Razorpay in test mode; `simulated` is a stand-in for tests; `none` means no keys yet.

Nothing here believes a browser. Money counts when Razorpay's server says so, about our order and for our amount.
"""

import hashlib
import hmac
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

import httpx
import structlog

from kosh.core.problems import Problem
from kosh.settings import get_settings

log = structlog.get_logger("kosh")
ADDRESS = "https://api.razorpay.com/v1"
WAITS_FOR = 6


@dataclass(frozen=True)
class Answer:
    state: Literal["waiting", "received", "declined"]
    their_payment: str = ""


class NotReachable(Exception):
    pass


class RefusedByCompany(NotReachable):
    """They answered, and said no."""


def name() -> Literal["razorpay", "simulated", "none"]:
    return get_settings().payments


# What the stand-in was told, by order. Only for tests and for trying Kosh without keys.
_simulated: dict[str, Answer] = {}


def simulate(their_order: str, answer: Literal["received", "declined"]) -> None:
    _simulated[their_order] = Answer(answer, f"sim_{their_order}")


async def new_order(request: UUID, amount: int, note: str) -> str:
    if name() == "simulated":
        return f"sim_{request.hex}"
    # The receipt is our own ID, so that a payment can be found from both sides. No name and no number goes out.
    content = {"amount": amount, "currency": "INR", "receipt": request.hex, "notes": {"for": note}}
    try:
        return str((await _call("POST", "/orders", content))["id"])
    except NotReachable:
        raise Problem(
            503,
            "no-gateway",
            "Razorpay does not answer. Take cash, or let the guest pay another way and mark it as paid.",
        ) from None


async def look(their_order: str, amount: int) -> Answer:
    """Asks about an order. Only a payment of exactly this amount counts."""
    if name() == "simulated":
        return _simulated.get(their_order, Answer("waiting"))
    payments = (await _call("GET", f"/orders/{their_order}/payments"))["items"]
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
    their_payment: str, amount: int, key: UUID, known: str | None
) -> tuple[Literal["accepted", "done", "failed"], str]:
    """Sends the money back, or looks how far a `known` refund is. The same key gets the same refund, never a second one."""
    if name() == "simulated":
        return "done", f"sim_{key.hex}"
    if known:
        answer = await _call("GET", f"/refunds/{known}")
    else:
        # The free kind, which takes some working days.
        content = {"amount": amount, "speed": "normal", "receipt": key.hex}
        answer = await _call("POST", f"/payments/{their_payment}/refund", content, {"X-Refund-Idempotency": key.hex})
    if answer["payment_id"] != their_payment or answer["amount"] != amount:
        raise RefusedByCompany("the refund is about something else")
    return REFUND_STATES[answer["status"]], str(answer["id"])


def is_signed(their_order: str, their_payment: str, signature: str) -> bool:
    """Razorpay Checkout signs what it tells the browser with our key secret."""
    secret = get_settings().razorpay_key_secret
    if secret is None:
        return False
    text = f"{their_order}|{their_payment}".encode()
    expected = hmac.new(secret.get_secret_value().encode(), text, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


async def _call(
    method: str, path: str, content: dict[str, Any] | None = None, headers: dict[str, str] | None = None
) -> Any:
    settings = get_settings()
    secret = settings.razorpay_key_secret.get_secret_value() if settings.razorpay_key_secret else ""
    try:
        async with httpx.AsyncClient(timeout=WAITS_FOR, auth=(settings.razorpay_key_id, secret)) as client:
            answer = await client.request(method, ADDRESS + path, json=content, headers=headers)
    except httpx.HTTPError as error:
        log.warning("Razorpay cannot be reached", reason=type(error).__name__)
        raise NotReachable from error
    if answer.is_error:
        log.error("Razorpay refused", status=answer.status_code, path=path.split("/")[1])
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
