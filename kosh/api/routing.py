"""How a request becomes one saved change: who is asking, one transaction, the answer, then the news to other screens.

`reads(owner)` and `changes(owner)` go in front of a function that takes a Context. A change carries an
`Idempotency-Key`, so sending it twice does it once.
"""

import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import wraps
from typing import Any
from uuid import UUID

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response

from kosh.core import commands
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.problems import Problem
from kosh.core.secrets import keyed_digest

type Enter = Callable[[Request, Context], Awaitable[None]]
type Endpoint = Callable[..., Awaitable[Any]]


def database_of(request: Request) -> Database:
    database: Database = request.app.state.database
    return database


@asynccontextmanager
async def entered(request: Request, enter: Enter) -> AsyncIterator[Context]:
    """A transaction for whoever is asking. The news goes out after it was saved."""
    async with database_of(request).transaction() as tx:
        context = Context(tx)
        await enter(request, context)
        yield context
    await context.after_saving()


def reads(enter: Enter) -> Callable[[Endpoint], Endpoint]:
    async def answer(request: Request, work: Callable[[Context], Awaitable[Any]]) -> Any:
        async with entered(request, enter) as context:
            return await work(context)

    return _endpoint(answer)


# What a device may do without a connection, by the name of its function: who may do it, and the function.
WAITING: dict[str, tuple[Enter, Endpoint]] = {}


def changes(enter: Enter, *, waits: bool = False) -> Callable[[Endpoint], Endpoint]:
    """With `waits`, a device may do it without a connection and tell the server later, through `/sync`."""

    async def answer(request: Request, work: Callable[[Context], Awaitable[Any]]) -> Any:
        command = _command_id(request)
        asked = keyed_digest("command", request.method, request.url.path, (await request.body()).hex())
        async with entered(request, enter) as context:
            context.command = command
            before = await commands.answered_before(context, command, asked, _count(request))
            if before is not None:
                request.state.changed = ["everything"]
                return Response(status_code=204) if before.content is None else JSONResponse(before.content)
            result = await work(context)
            await commands.save_answer(context, command, jsonable_encoder(result))
        request.state.changed = context.topics
        return result

    def wrap(work: Endpoint) -> Endpoint:
        if waits:
            WAITING[work.__name__] = (enter, work)
        return _endpoint(answer)(work)

    return wrap


def _command_id(request: Request) -> UUID:
    try:
        return UUID(request.headers["Idempotency-Key"])
    except KeyError, ValueError:
        raise Problem(400, "no-key", "This change came without its Idempotency-Key.") from None


def _count(request: Request) -> int | None:
    """Each device counts its changes, so that a missing one can be noticed later."""
    text = request.headers.get("X-Kosh-Count", "")
    return int(text) if text.isdecimal() and len(text) < 16 and int(text) > 0 else None


def _endpoint(answer: Callable[..., Awaitable[Any]]) -> Callable[[Endpoint], Endpoint]:
    """FastAPI sees the function with a `request` in the place of its `context`."""

    def wrap(work: Endpoint) -> Endpoint:
        signature = inspect.signature(work, eval_str=True)
        first, *others = signature.parameters.values()

        @wraps(work)
        async def endpoint(request: Request, **values: Any) -> Any:
            return await answer(request, lambda context: work(context, **values))

        request = inspect.Parameter("request", first.kind, annotation=Request)
        endpoint.__signature__ = signature.replace(parameters=[request, *others])  # type: ignore[attr-defined]
        return endpoint

    return wrap
