"""People who sign in to the Back office with a mobile number: owners, and managers whom an owner lets in."""

from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import refused
from kosh.core.secrets import digest, new_key


async def restaurant_of(context: Context, mobile: str) -> tuple[UUID, UUID | None] | None:
    """The person and restaurant behind a mobile number, before anyone is signed in."""
    row = await context.tx.one("select * from identity.owner_of(:mobile)", mobile=mobile)
    return (row.user_id, row.restaurant_id) if row else None


async def add_owner(context: Context, name: str, mobile: str, user: UUID | None = None) -> UUID:
    """Makes someone the owner of the restaurant that the transaction is for."""
    user = user or await _add_user(context, name, mobile)
    context.person = uuid7()
    await context.tx.run(
        "insert into identity.people (id, restaurant_id, name, title) values (:id, :restaurant, :name, 'Owner')",
        id=context.person, restaurant=context.restaurant_id, name=name,
    )  # fmt: skip
    await _add_member(context, user, "owner", context.person)
    return user


async def _add_user(context: Context, name: str, mobile: str) -> UUID:
    user = uuid7()
    await context.tx.run(
        "insert into identity.users (id, mobile, name) values (:id, :mobile, :name)", id=user, mobile=mobile, name=name
    )
    return user


async def _add_member(context: Context, user: UUID, kind: str, person: UUID) -> None:
    await context.tx.run(
        "insert into identity.memberships (user_id, restaurant_id, kind, person_id) values (:user, :restaurant, :kind, :person)"
        " on conflict (user_id, restaurant_id) do update set kind = excluded.kind, person_id = excluded.person_id, ended_at = null",
        user=user, restaurant=context.restaurant_id, kind=kind, person=person,
    )  # fmt: skip


# ---------- managers
async def managers(context: Context) -> set[UUID]:
    """Everyone whom the owner lets in."""
    rows = await context.tx.all(
        "select person_id from identity.memberships where kind = 'manager' and ended_at is null"
    )
    return {row.person_id for row in rows}


async def let_in(context: Context, person: UUID) -> None:
    """This person signs in with their own mobile number from now on, and sees what their role allows."""
    row = await context.tx.one(
        "select name, title, mobile from identity.people where id = :id and archived_at is null for update", id=person
    )
    if row is None or row.title != "Manager":
        raise refused("Only a manager can get into the Back office.")
    if not row.mobile:
        raise refused("Save their mobile number first. They sign in with it.")
    if person in await managers(context):
        return
    found = await restaurant_of(context, row.mobile)
    if found and found[1]:
        raise refused("This mobile number already signs in to a Back office.")
    user = found[0] if found else await _add_user(context, row.name, row.mobile)
    await _add_member(context, user, "manager", person)
    await audit.note(context, "access.given", subject=person)


async def shut_out(context: Context, person: UUID) -> None:
    """Signs a manager out at once, in every browser."""
    user = await context.tx.value(
        "update identity.memberships set ended_at = now() where person_id = :id and kind = 'manager' and ended_at is null"
        " returning user_id",
        id=person,
    )
    if user is None:
        return
    await context.tx.run(
        "update identity.sessions set ended_at = now() where user_id = :user and ended_at is null", user=user
    )
    await audit.note(context, "access.taken", subject=person)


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
    row = await context.tx.one(
        "select p.name, u.mobile from identity.users u, identity.people p where u.id = :user and p.id = :person",
        user=context.user, person=context.person,
    )  # fmt: skip
    if row is None:
        raise RuntimeError("The signed-in user is gone")
    return row.name, row.mobile


async def outlet_of(context: Context, person: UUID) -> UUID | None:
    """Where a manager works. Owners see every outlet."""
    outlet: UUID | None = await context.tx.value(
        "select r.outlet_id from identity.person_roles r join identity.memberships m on m.person_id = r.person_id"
        " where r.person_id = :person and m.kind = 'manager' and m.ended_at is null limit 1",
        person=person,
    )
    return outlet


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
