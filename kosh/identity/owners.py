"""People who sign in with a mobile number, and their open browsers."""

from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core.context import Context
from kosh.core.secrets import digest, new_key


async def restaurant_of(context: Context, mobile: str) -> tuple[UUID, UUID | None] | None:
    """The person and restaurant behind a mobile number, before anyone is signed in."""
    row = await context.tx.one("select * from identity.owner_of(:mobile)", mobile=mobile)
    return (row.user_id, row.restaurant_id) if row else None


async def add_owner(context: Context, name: str, mobile: str, user: UUID | None = None) -> UUID:
    """Makes someone the owner of the restaurant that the transaction is for."""
    if user is None:
        user = uuid7()
        await context.tx.run(
            "insert into identity.users (id, mobile, name) values (:id, :mobile, :name)",
            id=user,
            mobile=mobile,
            name=name,
        )
    await context.tx.run(
        "insert into identity.memberships (user_id, restaurant_id, kind) values (:user, :restaurant, 'owner')",
        user=user, restaurant=context.restaurant_id,
    )  # fmt: skip
    return user


async def open_session(context: Context, user: UUID, outlet: UUID) -> str:
    """Signs a browser in. The key goes into its cookie; we keep only a hash."""
    key = new_key()
    await context.tx.run(
        "insert into identity.sessions (id, restaurant_id, key_hash, user_id, outlet_id)"
        " values (:id, :restaurant, :key, :user, :outlet)",
        id=uuid7(), restaurant=context.restaurant_id, key=digest(key), user=user, outlet=outlet,
    )  # fmt: skip
    return key


async def enter(context: Context, key: str) -> Row[Any] | None:
    """Enters the restaurant of a signed-in browser."""
    row = await context.tx.one("select * from identity.enter_office(:key)", key=digest(key))
    if row:
        context.restaurant, context.outlet = row.restaurant_id, row.outlet_id
        context.user, context.person = row.user_id, row.person_id
    return row


async def name_and_mobile(context: Context) -> tuple[str, str]:
    row = await context.tx.one("select name, mobile from identity.users where id = :id", id=context.user)
    if row is None:
        raise RuntimeError("The signed-in user is gone")
    return row.name, row.mobile


async def look_at_outlet(context: Context, session: UUID, outlet: UUID) -> None:
    await context.tx.run("update identity.sessions set outlet_id = :outlet where id = :id", outlet=outlet, id=session)


async def end_session(context: Context, session: UUID) -> None:
    await context.tx.run(
        "update identity.sessions set ended_at = now() where id = :id and ended_at is null", id=session
    )


async def is_open(context: Context, session: UUID) -> bool:
    return bool(
        await context.tx.value("select 1 from identity.sessions where id = :id and ended_at is null", id=session)
    )
