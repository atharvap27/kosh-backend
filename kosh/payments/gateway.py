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


async def _call(method: str, path: str, content: dict[str, Any] | None = None) -> Any:
    settings = get_settings()
    secret = settings.razorpay_key_secret.get_secret_value() if settings.razorpay_key_secret else ""
    try:
        async with httpx.AsyncClient(timeout=WAITS_FOR, auth=(settings.razorpay_key_id, secret)) as client:
            answer = await client.request(method, ADDRESS + path, json=content)
    except httpx.HTTPError as error:
        log.warning("Razorpay cannot be reached", reason=type(error).__name__)
        raise NotReachable from error
    if answer.is_error:
        log.error("Razorpay refused", status=answer.status_code, path=path.split("/")[1])
        raise NotReachable
    return answer.json()


def is_from_razorpay(body: bytes, signature: str) -> bool:
    """The signature is made from the raw message and a secret that only Razorpay and we have."""
    secret = get_settings().razorpay_webhook_secret
    if secret is None:
        return False
    expected = hmac.new(secret.get_secret_value().encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())
