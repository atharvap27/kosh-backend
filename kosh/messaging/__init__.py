"""Messages to phones. `console` writes them to the server's log, `meta` sends them with WhatsApp's own service."""

import sys

import httpx
import structlog

from kosh.settings import get_settings

log = structlog.get_logger("kosh")


class MessageNotSent(Exception):
    pass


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
