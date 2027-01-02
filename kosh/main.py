"""The API. `uvicorn kosh.main:app` starts it."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.routing import APIRoute

from kosh.api import (
    assistant,
    bills,
    customers,
    dashboard,
    day,
    devices,
    guests,
    ideas,
    incoming,
    instagram,
    kitchen,
    live,
    menu,
    menu_import,
    office,
    payments,
    people,
    pictures,
    promote,
    reports,
    sales,
    settings,
    stock,
    sync,
    team,
    waitlist,
)
from kosh.api.access import address_of, way_of
from kosh.core.database import Database
from kosh.core.live import LiveChannel
from kosh.core.logs import set_up_logs
from kosh.core.problems import Problem, answer_to, install_problem_answers
from kosh.core.redis import close_redis, limit, redis_answers
from kosh.settings import get_settings

# A whole restaurant shares one address, and each device asks again after every change.
# Ten devices behind one address, on an evening with ten bills a minute, need about 1,600.
MOST_IN_A_MINUTE = 3000


@asynccontextmanager
async def running(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    app.state.database = Database(settings.database_url.get_secret_value(), settings.database_connections)
    app.state.live = LiveChannel()
    app.state.live.start()
    yield
    await app.state.live.stop()
    await app.state.database.close()
    await close_redis()


def create_app() -> FastAPI:
    set_up_logs()
    is_online = get_settings().place == "online"
    app = FastAPI(
        title="Kosh",
        lifespan=running,
        # The list of endpoints is for us, not for visitors.
        openapi_url=None if is_online else "/api/openapi.json",
        docs_url=None if is_online else "/api/docs",
        redoc_url=None,
        generate_unique_id_function=lambda route: route.name if isinstance(route, APIRoute) else "",
    )
    install_problem_answers(app)

    api = APIRouter(prefix="/api")
    for part in (
        devices,
        bills,
        incoming,
        waitlist,
        kitchen,
        payments,
        pictures,
        day,
        office,
        menu,
        menu_import,
        assistant,
        ideas,
        customers,
        people,
        dashboard,
        sales,
        reports,
        settings,
        stock,
        sync,
        team,
        promote,
        instagram,
        guests,
        live,
    ):
        api.include_router(part.router)

    @api.get("/health")
    async def health() -> dict[str, str]:
        """Says only that the server answers. It must stay quick, because apps ask it to know if they are online."""
        return {"status": "ok"}

    @api.get("/connection", include_in_schema=False)
    async def connection(request: Request) -> dict[str, str | bool]:
        """Tells visitors how the server sees them. For checking Vercel, Render, the database and Redis from outside."""
        database, redis = await request.app.state.database.answers(), await redis_answers()
        return {"way": way_of(request), "address": address_of(request), "database": database, "redis": redis}

    app.include_router(api)

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        try:
            if request.url.path != "/api/health":
                await limit(
                    f"requests:{address_of(request)}", MOST_IN_A_MINUTE, 60, "Too many requests. Wait a minute."
                )
                _check_origin(request)
        except Problem as problem:
            return answer_to(problem)
        response = await call_next(request)
        # Which topics this change was about, so that the app loads only those again.
        changed = getattr(request.state, "changed", None)
        if changed is not None:
            response.headers["X-Kosh-Changed"] = ",".join(changed)
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    return app


def _check_origin(request: Request) -> None:
    """A page on another website must not change anything for someone who is signed in here."""
    origin = request.headers.get("Origin")
    if request.method == "GET" or origin is None or origin in get_settings().origins:
        return
    # On the laptop, the page and the API have the same address, whatever it is.
    if get_settings().place != "online" and origin.split("://")[-1] == request.headers.get("Host"):
        return
    raise Problem(403, "other-website", "This request came from another website.")


app = create_app()
