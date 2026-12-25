"""Sign-in codes for owners. A code belongs to the browser that asked for it."""

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid7

from kosh.core import jobs
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import job
from kosh.core.problems import Problem, too_many
from kosh.core.redis import limit
from kosh.core.secrets import digest, digit_code, is_same, keyed_digest
from kosh.core.times import now
from kosh.messaging import MessageNotSent, send_code

MOST_TRIES = 3
RESEND_AFTER = timedelta(seconds=30)
WORKS_FOR_MINUTES = 10
WORKER_TAKES = 2.0  # seconds, at most, when it runs


@dataclass
class NewOwner:
    owner: str
    restaurant: str
    city: str


@dataclass
class Asked:
    code: UUID
    job: UUID


@dataclass
class Checked:
    """What happened when a browser typed a code."""

    status: Literal["ok", "wrong", "expired"]
    tries_left: int = 0
    mobile: str = ""
    registration: NewOwner | None = None


async def may_ask(address: str) -> None:
    """Counts every request, also for numbers that no restaurant uses."""
    await limit(f"codes:{address}", 20, 3600, "Too many codes were asked for from here. Try again in an hour.")
    await limit("codes:all", 300, 3600, "Too many codes were asked for. Try again in an hour.")


async def ask(context: Context, mobile: str, browser: str, registration: NewOwner | None = None) -> Asked:
    """Saves the wish for a code. The worker makes the code and sends it."""
    recent = await context.tx.one(
        "select count(*) filter (where asked_at > now() - interval '15 minutes') as quarter, count(*) as day,"
        " max(asked_at) as last from identity.sign_in_codes where mobile = :mobile and asked_at > now() - interval '1 day'",
        mobile=mobile,
    )  # fmt: skip
    if recent and recent.last and recent.last + RESEND_AFTER > now():
        raise too_many("A code was sent just now. Wait half a minute, then ask for another one.")
    if recent and (recent.quarter >= 3 or recent.day >= 10):
        raise too_many("Too many codes were sent to this number. Try again in 15 minutes.")
    code = uuid7()
    await context.tx.run(
        "update identity.sign_in_codes set expires_at = now() where browser = :browser and used_at is null",
        browser=digest(browser),
    )
    await context.tx.run(
        "insert into identity.sign_in_codes (id, mobile, browser, registration)"
        " values (:id, :mobile, :browser, cast(:registration as jsonb))",
        id=code, mobile=mobile, browser=digest(browser),
        registration=json.dumps(vars(registration)) if registration else None,
    )  # fmt: skip
    job = await context.later("identity.send_code", urgent=True, code=str(code))
    return Asked(code, job)


async def wait_until_sent(database: Database, asked: Asked, seconds: float = 12) -> None:
    """The screen must not say "sent" when WhatsApp refused the message."""
    for waited in range(int(seconds / 0.25)):
        if waited * 0.25 == WORKER_TAKES:
            # The worker may still be starting. If it has the job after all, this does nothing.
            await jobs.do(database, asked.job)
        async with database.transaction() as tx:
            state = await tx.value("select state from identity.sign_in_codes where id = :id", id=asked.code)
        if state == "sent":
            return
        if state == "failed":
            break
        await asyncio.sleep(0.25)
    raise Problem(503, "message-failed", "WhatsApp did not take the message. Try again in a minute.")


async def on_its_way(context: Context, browser: str) -> tuple[str, datetime] | None:
    """The number that this browser's code went to, and when it may ask for another one."""
    row = await context.tx.one(
        "select mobile, asked_at from identity.sign_in_codes where browser = :browser and used_at is null"
        " order by asked_at desc limit 1",
        browser=digest(browser),
    )
    return (row.mobile, row.asked_at + RESEND_AFTER) if row else None


async def ask_again(context: Context, browser: str) -> Asked | None:
    row = await context.tx.one(
        "select mobile, registration from identity.sign_in_codes where browser = :browser and used_at is null"
        " order by asked_at desc limit 1",
        browser=digest(browser),
    )
    if row is None:
        return None
    return await ask(context, row.mobile, browser, NewOwner(**row.registration) if row.registration else None)


async def check(context: Context, browser: str, typed: str) -> Checked:
    row = await context.tx.one(
        "select id, mobile, code_hash, registration, wrong_tries, expires_at from identity.sign_in_codes"
        " where browser = :browser and used_at is null order by asked_at desc limit 1 for update",
        browser=digest(browser),
    )
    if row is None or row.code_hash is None or row.wrong_tries >= MOST_TRIES or row.expires_at <= now():
        return Checked("expired")
    if not is_same(bytes(row.code_hash), _hash(row.id, typed)):
        await context.tx.run(
            "update identity.sign_in_codes set wrong_tries = wrong_tries + 1 where id = :id", id=row.id
        )
        left = MOST_TRIES - row.wrong_tries - 1
        return Checked("wrong", tries_left=left) if left else Checked("expired")
    await context.tx.run("update identity.sign_in_codes set used_at = now() where id = :id", id=row.id)
    return Checked("ok", mobile=row.mobile, registration=NewOwner(**row.registration) if row.registration else None)


def _hash(code_id: UUID, code: str) -> bytes:
    return keyed_digest("sign-in", str(code_id), code)


@job("identity.send_code")
async def _send_code(database: Database, _: UUID | None, details: dict[str, str]) -> None:
    code_id, code = UUID(details["code"]), digit_code(6)
    async with database.transaction() as tx:
        # An expired code, or one that another try already sent, is never sent.
        row = await tx.one(
            "update identity.sign_in_codes set code_hash = :hash"
            " where id = :id and state = 'waiting' and used_at is null and expires_at > now() returning mobile",
            id=code_id, hash=_hash(code_id, code),
        )  # fmt: skip
    if row is None:
        return
    try:
        await send_code(row.mobile, code, WORKS_FOR_MINUTES)
        state = "sent"
    except MessageNotSent:
        state = "failed"
    async with database.transaction() as tx:
        await tx.run("update identity.sign_in_codes set state = :state where id = :id", state=state, id=code_id)


async def forget_old(database: Database) -> None:
    async with database.transaction() as tx:
        await tx.run("delete from identity.sign_in_codes where asked_at < now() - interval '1 day'")
