"""Connecting the restaurant's Instagram account. The owner signs in on Instagram's own page, so Kosh never sees the password."""

from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import StringConstraints

from kosh.api.access import owner
from kosh.api.routing import changes, reads
from kosh.api.shapes import Shape
from kosh.core.context import Context
from kosh.promote import instagram
from kosh.settings import get_settings

router = APIRouter()


class InstagramAccount(Shape):
    # "not-possible": this server is not registered at Instagram.
    state: Literal["not-possible", "off", "connected", "ended"]
    username: str
    # A stand-in. Nothing reaches the real Instagram.
    is_sample: bool


class SignInPage(Shape):
    address: str


class CameBack(Shape):
    code: Annotated[str, StringConstraints(min_length=1, max_length=2000)]
    state: Annotated[str, StringConstraints(min_length=1, max_length=200)]


@router.get("/office/instagram")
@reads(owner)
async def get_instagram(context: Context) -> InstagramAccount:
    found, how = await instagram.connected(context), get_settings().instagram
    state = ("ended" if found.has_ended else "connected") if found else "not-possible" if how == "none" else "off"
    return InstagramAccount(state=state, username=found.username if found else "", is_sample=how == "simulated")


@router.post("/office/instagram/start")
@changes(owner)
async def start_instagram(context: Context) -> SignInPage:
    return SignInPage(address=instagram.start(context))


@router.post("/office/instagram", status_code=204)
@changes(owner)
async def connect_instagram(context: Context, body: CameBack) -> None:
    await instagram.finish(context, body.code, body.state)
    context.changed("settings", "promote")


@router.delete("/office/instagram", status_code=204)
@changes(owner)
async def disconnect_instagram(context: Context) -> None:
    await instagram.disconnect(context)
    context.changed("settings", "promote")
