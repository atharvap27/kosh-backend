"""The restaurant's Instagram account, and posts that go there. Nothing is posted that the owner did not approve."""

import asyncio
from collections.abc import Sequence
from typing import Any, NamedTuple
from uuid import UUID, uuid7

import structlog
from sqlalchemy import Row

from kosh.core import audit
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import MOST_TRIES, job
from kosh.core.problems import Problem, refused
from kosh.core.secrets import is_same, keyed_digest, seal, unseal
from kosh.core.times import now
from kosh.promote import meta
from kosh.settings import get_settings

log = structlog.get_logger("kosh")
# The Back office itself. It knows from the address that Instagram sent the owner back.
BACK_TO = "/office/"
# Between leaving Kosh for Instagram's page and coming back.
SIGN_IN_SECONDS = 1800
LOOKS, WAITS_BETWEEN = 10, 3.0
LONGEST_CAPTION = 2200


class Connected(NamedTuple):
    username: str
    has_ended: bool
    is_sample: bool


def check_possible() -> None:
    if get_settings().instagram == "none":
        raise refused("Kosh is not registered at Instagram yet. Download the poster and post it yourself.")


async def _open(context: Context) -> Row[Any] | None:
    return await context.tx.one("select * from promote.instagram_accounts where ended_at is null")


async def connected(context: Context) -> Connected | None:
    row = await _open(context)
    return Connected(row.username, row.token_ends_at <= now(), row.provider == "simulated") if row else None


# ---------- signing in there
def _state(context: Context, until: int) -> str:
    """Shows that the same person comes back who left."""
    proof = keyed_digest("instagram", str(context.restaurant_id), str(context.person_id), str(until)).hex()
    return f"{until}.{proof}"


def start(context: Context) -> str:
    """The address of Instagram's own page, where the owner signs in and agrees."""
    check_possible()
    settings = get_settings()
    state = _state(context, round(now().timestamp()) + SIGN_IN_SECONDS)
    if settings.instagram == "simulated":
        return f"?code=sample&state={state}"
    return meta.sign_in_address(settings.web_address + BACK_TO, state)


async def finish(context: Context, code: str, state: str) -> None:
    check_possible()
    until, _, _ = state.partition(".")
    if not until.isdecimal() or not is_same(state.encode(), _state(context, int(until)).encode()) or int(until) < now().timestamp():  # fmt: skip
        raise refused("This took too long, or it began on another device. Connect Instagram again.")
    provider = get_settings().instagram
    try:
        if provider == "simulated":
            profile, token = meta.Profile("1", "sample_restaurant"), meta.Token("sample", now().replace(year=now().year + 1))  # fmt: skip
        else:
            token = await meta.token_for(code, get_settings().web_address + BACK_TO)
            profile = await meta.profile(token.text)
    except meta.Refused as error:
        raise refused(f"Instagram did not connect the account. {error}".strip()) from error
    except meta.NotReachable as error:
        raise Problem(503, "not-reachable", "Instagram does not answer right now. Try again in a minute.") from error
    await _end(context)
    account = uuid7()
    await context.tx.run(
        "insert into promote.instagram_accounts (id, restaurant_id, provider, user_id, username, sealed_token, token_ends_at, connected_by)"
        " values (:id, :restaurant, :provider, :user, :name, :token, :ends, :by)",
        id=account, restaurant=context.restaurant_id, provider=provider, user=profile.user_id, name=profile.username,
        token=_seal(context, account, token.text), ends=token.ends_at, by=context.person_id,
    )  # fmt: skip
    await audit.note(context, "instagram.connected", after={"name": profile.username})


def _seal(context: Context, account: UUID, token: str) -> bytes:
    return seal(token, "instagram", str(context.restaurant_id), str(account))


def _token(context: Context, row: Row[Any]) -> str:
    token = unseal(row.sealed_token, "instagram", str(context.restaurant_id), str(row.id)) if row.sealed_token else None
    if token is None or row.token_ends_at <= now():
        raise meta.SignInAgain
    return token


async def _end(context: Context) -> int:
    await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 12))", id=str(context.restaurant_id))
    return await context.tx.run("update promote.instagram_accounts set ended_at = now(), sealed_token = null where ended_at is null")  # fmt: skip


async def disconnect(context: Context) -> None:
    if await _end(context):
        await audit.note(context, "instagram.disconnected")


# ---------- posting
async def check_ready(context: Context, picture: UUID | None) -> None:
    """Before the owner's post is taken."""
    found = await connected(context)
    if found is None:
        raise refused("Connect your Instagram account in Settings first.")
    if found.has_ended:
        raise refused("Your Instagram connection has ended. Connect it again in Settings.")
    if picture is None or not await context.tx.value(
        "select 1 from core.files where id = :id and kind = 'poster-photo' and content_type = 'image/jpeg'", id=picture
    ):
        raise refused("The poster did not arrive. Try again.")


def _caption(post: Row[Any]) -> str:
    said = {"english": [post.caption], "hindi": [post.caption_hindi], "both": [post.caption, post.caption_hindi]}
    tags = " ".join(f"#{tag}" for tag in (post.poster.get("art") or {}).get("tags", []))
    return "\n\n".join([*said[post.language], *([tags] if tags else [])])[:LONGEST_CAPTION]


async def hand_over(context: Context, post: UUID) -> None:
    """Its time has come. The rest needs Instagram's answers, so it is a job of its own."""
    account = await _open(context)
    added = await context.tx.run(
        "insert into promote.instagram_posts (post_id, restaurant_id, account_id, state, problem, ended_at)"
        " values (:post, :restaurant, :account, :state, :problem, case when :state = 'failed' then now() end) on conflict do nothing",
        post=post, restaurant=context.restaurant_id, account=account and account.id, state="waiting" if account else "failed",
        problem=None if account else "Instagram was disconnected before this post went out.",
    )  # fmt: skip
    if added and account:
        await context.later("instagram.post", post=str(post))


async def results(context: Context, posts: Sequence[UUID]) -> dict[UUID, Row[Any]]:
    rows = await context.tx.all(
        "select p.post_id, p.state, p.link, p.problem, a.provider from promote.instagram_posts p"
        " left join promote.instagram_accounts a on a.id = p.account_id where p.post_id = any(:posts)",
        posts=list(posts),
    )
    return {row.post_id: row for row in rows}


@job("instagram.post")
async def post(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    if restaurant is None:
        return
    wanted, link, problem = UUID(details["post"]), "", ""
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant)
        line = await tx.one(
            "update promote.instagram_posts set tries = tries + 1 where post_id = :id and state = 'waiting' returning *",
            id=wanted,
        )
        if line is None:
            return
        row = await tx.one("select * from promote.posts where id = :id", id=wanted)
        account = await tx.one("select * from promote.instagram_accounts where id = :id", id=line.account_id)
        if row is None or account is None:
            return
    try:
        if account.provider == "meta":
            link = await _post(database, restaurant, row, account, _token(context, account), line.container)
    except meta.SignInAgain:
        problem = "Instagram wants you to sign in again. Connect it again in Settings, then post this once more."
    except meta.Refused as error:
        problem = f"Instagram did not take this post. {error}".strip()
    except meta.NotReachable:
        if line.tries < MOST_TRIES:
            raise  # The job starts again a little later, and goes on where it stopped.
        problem = "Instagram did not answer for some minutes. Look there first whether your post is up. If not, post it again."
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant)
        await tx.run(
            "update promote.instagram_posts set state = :state, link = :link, problem = :problem, ended_at = now() where post_id = :id",
            id=wanted, state="failed" if problem else "posted", link=link, problem=problem or None,
        )  # fmt: skip
        context.changed("promote")
    await context.after_saving()


async def _post(database: Database, restaurant: UUID, post: Row[Any], account: Row[Any], token: str, container: str | None) -> str:  # fmt: skip
    if container is None:
        picture = f"{get_settings().web_address}/api/files/{post.picture_id}"
        container = await meta.take_picture(account.user_id, token, picture, _caption(post))
        async with database.transaction(restaurant) as tx:
            await tx.run("update promote.instagram_posts set container = :it where post_id = :id", it=container, id=post.id)  # fmt: skip
    for _ in range(LOOKS):
        state = await meta.state_of(container, token)
        if state == "PUBLISHED":
            # An earlier try got this far. Instagram does not say which post it became.
            return f"https://www.instagram.com/{account.username}/"
        if state == "FINISHED":
            media = await meta.publish(account.user_id, token, container)
            try:
                return await meta.link_to(media, token)
            except meta.NotReachable, meta.Refused:
                return f"https://www.instagram.com/{account.username}/"
        if state != "IN_PROGRESS":
            raise meta.Refused("It could not use the picture.")
        await asyncio.sleep(WAITS_BETWEEN)
    raise meta.NotReachable("still in progress")


async def renew(database: Database) -> None:
    """Now and then. A key that nobody renews ends after 60 days."""
    async with database.transaction() as tx:
        rows = await tx.all("select * from promote.instagram_to_renew()")
    for row in rows:
        async with database.transaction(row.restaurant_id) as tx:
            context = Context(tx, restaurant=row.restaurant_id)
            account = await tx.one("select * from promote.instagram_accounts where id = :id for update", id=row.id)
            if account is None or account.ended_at:
                continue
            try:
                token = await meta.renewed(_token(context, account))
            except (meta.NotReachable, meta.Refused) as error:
                # It is tried again in an hour, until the key ends. Then Settings says so.
                log.warning("instagram key not renewed", account=str(row.id), reason=type(error).__name__)
                continue
            await tx.run(
                "update promote.instagram_accounts set sealed_token = :token, token_ends_at = :ends, renewed_at = now() where id = :id",
                id=row.id, token=_seal(context, row.id, token.text), ends=token.ends_at,
            )  # fmt: skip
