"""The live channel. A socket says "server is here" every few seconds, and names what changed."""

import asyncio
import contextlib
import json
from dataclasses import asdict

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect

from kosh.api.access import address_of, app_of, device, guest, office
from kosh.api.routing import entered
from kosh.api.shapes import LiveTicket
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.live import LiveChannel, News, Ticket, new_ticket, use_ticket
from kosh.core.problems import Problem
from kosh.core.redis import RedisProblem, limit
from kosh.floor import visits
from kosh.identity import devices, owners
from kosh.settings import get_settings

router = APIRouter()

SAYS_HELLO_EVERY = 4
CHECKS_ACCESS_EVERY = 30
WAITS_FOR_TICKET = 5
NO_ACCESS = 4401
# Where the Windows app shows its screens. Its other requests come with the address of Kosh itself.
WINDOWS_APP = "http://tauri.localhost"
# What a guest's screen shows. The news says only that something changed, never what.
FOR_GUESTS = {"everything", "menu", "settings", "orders", "bills", "tables", "kitchen", "waiter"}
ENTER = {"counter": device, "kitchen": device, "office": office, "guest": guest}


@router.post("/live/ticket")
async def get_live_ticket(request: Request) -> LiveTicket:
    app = app_of(request)
    if app == "guest":
        await limit(f"guest-ticket:{address_of(request)}", 120, 60, "Too many tries. Wait a minute.")
    async with entered(request, ENTER[app]) as context:
        session = request.state.session if app == "office" else None
        ticket = Ticket(context.restaurant_id, context.device, session, context.visit)
    try:
        return LiveTicket(ticket=await new_ticket(ticket), url=get_settings().live_url)
    except RedisProblem:
        raise Problem(503, "no-live-channel", "Live updates are not there right now.") from None


@router.websocket("/live")
async def live(socket: WebSocket) -> None:
    if not _is_our_address(socket):
        await socket.close(NO_ACCESS)
        return
    await socket.accept()
    # The ticket comes as the first message, because addresses end up in logs.
    try:
        key = await asyncio.wait_for(socket.receive_text(), WAITS_FOR_TICKET)
        ticket = await use_ticket(key)
    except (TimeoutError, WebSocketDisconnect, KeyError, *RedisProblem):
        ticket = None
    if ticket is None:
        await _hang_up(socket)
        return
    channel: LiveChannel = socket.app.state.live
    listener = channel.join(ticket.restaurant)
    tasks = [
        asyncio.create_task(_send_news(socket, listener.news, FOR_GUESTS if ticket.is_guest else None)),
        asyncio.create_task(_until_closed(socket)),
        asyncio.create_task(_until_no_access(socket.app.state.database, ticket)),
    ]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        channel.leave(listener)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await _hang_up(socket)


async def _hang_up(socket: WebSocket) -> None:
    """Also says it in a message, because Render's network keeps the real goodbye to itself for 20 seconds."""
    with contextlib.suppress(RuntimeError, WebSocketDisconnect):
        await socket.send_text(json.dumps({"topics": [], "end": True}))
        await socket.close(NO_ACCESS)


def _is_our_address(socket: WebSocket) -> bool:
    """Browsers always say which page opens a socket. No website can have the address of the Windows app."""
    origin = socket.headers.get("Origin", "")
    return origin in [*get_settings().origins, WINDOWS_APP] or origin.split("://")[-1] == socket.headers.get("Host")


async def _send_news(socket: WebSocket, news: asyncio.Queue[News], only: set[str] | None) -> None:
    # The first hello goes out at once: from now on nothing is missed, so the app reads everything again.
    latest = News([])
    while True:
        if only is not None:
            latest = News([topic for topic in latest.topics if topic in only], latest.command)
        await socket.send_text(json.dumps(asdict(latest)))
        try:
            latest = await asyncio.wait_for(news.get(), SAYS_HELLO_EVERY)
        except TimeoutError:
            latest = News([])


async def _until_closed(socket: WebSocket) -> None:
    with contextlib.suppress(WebSocketDisconnect):
        while True:
            await socket.receive_text()


async def _until_no_access(database: Database, ticket: Ticket) -> None:
    """Ends when the device was removed, the owner signed out or the guests left. Also keeps the device "online" in the Back office."""
    while True:
        await asyncio.sleep(CHECKS_ACCESS_EVERY)
        async with database.transaction(ticket.restaurant) as tx:
            context = Context(tx, restaurant=ticket.restaurant)
            if ticket.device and not await devices.still_works(context, ticket.device):
                return
            if ticket.visit and not await visits.visit(context, ticket.visit):
                return
            if ticket.session and not await owners.is_open(context, ticket.session):
                return
