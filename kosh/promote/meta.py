"""Instagram's own interface, as Meta's pages for "Instagram API with Instagram Login" describe it.

https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/business-login
https://developers.facebook.com/docs/instagram-platform/content-publishing
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
import structlog

from kosh.core.times import now
from kosh.settings import get_settings

log = structlog.get_logger("kosh")
SIGN_IN = "https://www.instagram.com/oauth/authorize"
CODES = "https://api.instagram.com/oauth/access_token"
GRAPH = "https://graph.instagram.com"
VERSION = "v27.0"
SCOPES = "instagram_business_basic,instagram_business_content_publish"
# The number that Meta gives errors about a key that ended or was taken back.
WRONG_TOKEN = 190
SECONDS = 30
# Only the tests use one.
transport: httpx.AsyncBaseTransport | None = None


class NotReachable(Exception):
    """No answer, or trouble at Meta. It may work a little later."""


class Refused(Exception):
    """They answered, and said no. The text is theirs, for the owner."""


class SignInAgain(Refused):
    pass


@dataclass(frozen=True)
class Token:
    text: str = field(repr=False)
    ends_at: datetime


@dataclass(frozen=True)
class Profile:
    user_id: str
    username: str


def sign_in_address(back_to: str, state: str) -> str:
    asked = {"client_id": get_settings().instagram_app_id, "redirect_uri": back_to, "response_type": "code", "scope": SCOPES, "state": state}  # fmt: skip
    return f"{SIGN_IN}?{urlencode(asked)}"


async def _ask(method: str, address: str, **more: Any) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=SECONDS, transport=transport) as http:
            answer = await http.request(method, address, **more)
        said = answer.json()
    except (httpx.HTTPError, ValueError) as error:
        raise NotReachable(type(error).__name__) from None
    if answer.is_success:
        # Some of Meta's answers are inside a list called data.
        inside = said.get("data")
        found: dict[str, Any] = inside[0] if isinstance(inside, list) and inside else said
        return found
    problem = said.get("error") if isinstance(said.get("error"), dict) else said
    text = str(problem.get("error_user_msg") or problem.get("message") or problem.get("error_message") or "")[:300]
    # Never the address, because keys can be in it.
    log.warning("instagram", status=answer.status_code, code=problem.get("code"), said=text)
    if problem.get("code") == WRONG_TOKEN:
        raise SignInAgain(text)
    if answer.status_code >= 500 or problem.get("is_transient"):
        raise NotReachable(str(answer.status_code))
    raise Refused(text)


def _token(said: dict[str, Any]) -> Token:
    return Token(said["access_token"], now() + timedelta(seconds=int(said["expires_in"])))


async def token_for(code: str, back_to: str) -> Token:
    settings = get_settings()
    secret = settings.instagram_app_secret.get_secret_value() if settings.instagram_app_secret else ""
    sent = {"client_id": settings.instagram_app_id, "client_secret": secret, "grant_type": "authorization_code", "redirect_uri": back_to, "code": code}  # fmt: skip
    short = await _ask("POST", CODES, data=sent)
    long = {"grant_type": "ig_exchange_token", "client_secret": secret, "access_token": short["access_token"]}
    return _token(await _ask("GET", f"{GRAPH}/access_token", params=long))


async def renewed(token: str) -> Token:
    return _token(await _ask("GET", f"{GRAPH}/refresh_access_token", params={"grant_type": "ig_refresh_token", "access_token": token}))  # fmt: skip


async def _graph(method: str, path: str, token: str, **values: str) -> dict[str, Any]:
    where = {"params": values} if method == "GET" else {"data": values}
    return await _ask(method, f"{GRAPH}/{VERSION}/{path}", headers={"Authorization": f"Bearer {token}"}, **where)


async def profile(token: str) -> Profile:
    said = await _graph("GET", "me", token, fields="user_id,username")
    return Profile(str(said["user_id"]), str(said["username"]))


async def take_picture(user_id: str, token: str, picture: str, caption: str) -> str:
    """Instagram loads the picture from this address. Nobody sees it yet."""
    return str((await _graph("POST", f"{user_id}/media", token, image_url=picture, caption=caption))["id"])


async def state_of(container: str, token: str) -> str:
    """IN_PROGRESS, FINISHED, PUBLISHED, ERROR or EXPIRED."""
    return str((await _graph("GET", container, token, fields="status_code"))["status_code"])


async def publish(user_id: str, token: str, container: str) -> str:
    return str((await _graph("POST", f"{user_id}/media_publish", token, creation_id=container))["id"])


async def link_to(media: str, token: str) -> str:
    return str((await _graph("GET", media, token, fields="permalink")).get("permalink", ""))
