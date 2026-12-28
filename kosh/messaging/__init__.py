"""Messages to phones. `console` writes them to the server's log, `meta` sends them with WhatsApp's own service."""

import sys
from collections.abc import Sequence
from datetime import date, datetime
from typing import Literal
from uuid import UUID, uuid7

import httpx
import structlog

from kosh.core.context import Context
from kosh.settings import get_settings

log = structlog.get_logger("kosh")


class MessageNotSent(Exception):
    pass


async def write_down(
    context: Context,
    kind: Literal["e-bill", "z-report", "personal", "for-accountant", "purchase-order", "roster", "payslip", "offer"],
    subject: UUID,
    mobile: str,
    text: str,
) -> None:
    """Nothing is sent yet: WhatsApp needs an approved text for each kind of message first. So the apps must not say "sent"."""
    await context.tx.run(
        "insert into messaging.messages (id, restaurant_id, outlet_id, kind, subject_id, mobile, text, state, done_at)"
        " values (:id, :restaurant, :outlet, :kind, :subject, :mobile, :text, 'only written down', now())",
        id=uuid7(), restaurant=context.restaurant_id, outlet=context.outlet, kind=kind, subject=subject, mobile=mobile, text=text,
    )  # fmt: skip


async def forget(context: Context, mobile: str) -> None:
    """The customer was removed."""
    await context.tx.run("update messaging.messages set mobile = '', text = '' where mobile = :mobile", mobile=mobile)


async def written_since(context: Context, day: date) -> int:
    count: int = await context.tx.value("select count(*) from messaging.messages where created_at >= :day", day=day)
    return count


async def offers_since(context: Context, start: datetime) -> int:
    """How many offers the restaurant wrote. One post at a time, so that two together stay below the limit of a day."""
    await context.tx.run(
        "select pg_advisory_xact_lock(hashtextextended('offers ' || :restaurant, 0))",
        restaurant=str(context.restaurant_id),
    )
    count: int = await context.tx.value(
        "select count(*) from messaging.messages where kind = 'offer' and created_at >= :start", start=start
    )
    return count


async def who_has(context: Context, post: UUID) -> set[str]:
    rows = await context.tx.all(
        "select mobile from messaging.messages where subject_id = :post and kind = 'offer'", post=post
    )
    return {row.mobile for row in rows}


async def reached(context: Context, posts: Sequence[UUID]) -> dict[UUID, tuple[int, int]]:
    """By post: for how many people there is a message, and how many of these were sent."""
    rows = await context.tx.all(
        "select subject_id, count(*) as written, count(*) filter (where state = 'sent') as sent from messaging.messages"
        " where kind = 'offer' and subject_id = any(:posts) group by subject_id",
        posts=list(posts),
    )
    return {row.subject_id: (row.written, row.sent) for row in rows}


async def send_code(mobile: str, code: str, minutes: int) -> None:
    if get_settings().messages == "meta":
        await _send_template(mobile, code)
        return
    text = f"{code} is your Kosh code. It works for {minutes} minutes."
    # On purpose past the log's filter: in console mode this is the only way to get the code.
    print(
        f"\n  WhatsApp to +91 {mobile[:5]} {mobile[5:]} (not sent, only written here):\n  {text}\n",
        flush=True,
        file=sys.stderr,
    )


async def _send_template(mobile: str, code: str) -> None:
    """Meta sends only texts that it approved before, so the code goes into a template for sign-in codes."""
    settings = get_settings()
    parameter = [{"type": "text", "text": code}]
    message = {
        "messaging_product": "whatsapp",
        "to": f"91{mobile}",
        "type": "template",
        "template": {
            "name": settings.meta_code_template,
            "language": {"code": settings.meta_language},
            "components": [
                {"type": "body", "parameters": parameter},
                {"type": "button", "sub_type": "url", "index": "0", "parameters": parameter},
            ],
        },
    }
    token = settings.meta_token.get_secret_value() if settings.meta_token else ""
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            answer = await client.post(
                f"https://graph.facebook.com/v26.0/{settings.meta_phone_number_id}/messages",
                json=message, headers={"Authorization": f"Bearer {token}"},
            )  # fmt: skip
    except httpx.HTTPError as error:
        log.error("WhatsApp cannot be reached", reason=type(error).__name__)
        raise MessageNotSent from error
    if answer.is_error:
        problem = answer.json().get("error", {}) if "json" in answer.headers.get("content-type", "") else {}
        log.error(
            "WhatsApp refused a message",
            status=answer.status_code,
            problem=problem.get("code"),
            title=problem.get("message"),
        )
        raise MessageNotSent
