"""People who work in the restaurant, their roles, and what each role may do."""

from collections.abc import Sequence
from datetime import date, time, timedelta
from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh import restaurants
from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import not_allowed, not_found, refused
from kosh.identity import owners
from kosh.identity.pins import PinCheck, check, forget_tries, hash_pin, keep_for_devices

# The names of the lines in the roles table. The two lines for discounts are one right, with and without a limit.
RIGHT_NAMES: list[tuple[str, str, bool]] = [
    ("Take orders and bill", "bill.make", False),
    ("Give discount up to 10%", "bill.discount", True),
    ("Give larger discounts", "bill.discount", False),
    ("Void a bill or refund", "bill.void", False),
    ("Close the day", "day.close", False),
    ("Mark dishes ready", "dish.ready", False),
    ("Mark a dish out of stock", "dish.out", False),
    ("Change menu and prices", "menu.edit", False),
    ("See sales and reports", "sales.see", False),
    ("See pay", "pay.see", False),
    ("Manage stock and buying", "stock.manage", False),
    ("Manage roster and attendance", "roster.manage", False),
    ("See customers and send offers", "customers.manage", False),
]

USUAL_ROLES: dict[str, list[str]] = {
    "Manager": [
        "Take orders and bill", "Give larger discounts", "Void a bill or refund", "Close the day", "Mark dishes ready",
        "Mark a dish out of stock", "See sales and reports", "Manage stock and buying", "Manage roster and attendance",
    ],
    "Cashier": ["Take orders and bill", "Give discount up to 10%", "Close the day", "Mark a dish out of stock"],
    "Captain": ["Take orders and bill"],
    "Chef": ["Mark dishes ready", "Mark a dish out of stock"],
}  # fmt: skip


def role_of(title: str) -> str:
    """Chefs of every kind and helpers share one role."""
    return "Chef" if title.endswith("chef") or title == "Helper" else title


async def add_usual_roles(context: Context) -> None:
    await save_roles(context, [(name, set(rights)) for name, rights in USUAL_ROLES.items()], quietly=True)


async def roles(context: Context) -> list[tuple[str, set[str]]]:
    """Each role with the names of the lines that are ticked for it."""
    rows = await context.tx.all(
        "select r.name, coalesce(jsonb_object_agg(x.right_code, x.limited) filter (where x.right_code is not null), '{}') as rights"
        " from identity.roles r left join identity.role_rights x on x.role_id = r.id"
        " group by r.id order by r.position"
    )
    return [(row.name, _ticked(row.rights)) for row in rows]


def _ticked(rights: dict[str, bool]) -> set[str]:
    # Without a limit, a role may also do what is inside the limit.
    return {name for name, code, limited in RIGHT_NAMES if code in rights and (limited or not rights[code])}


async def save_roles(context: Context, wanted: list[tuple[str, set[str]]], *, quietly: bool = False) -> None:
    names = [name for name, _ in wanted]
    if len(set(names)) != len(names):
        raise refused("Two roles have the same name.")
    before = {} if quietly else dict(await roles(context))
    in_use = await context.tx.one(
        "select r.name from identity.roles r join identity.person_roles p on p.role_id = r.id"
        " join identity.people x on x.id = p.person_id and x.archived_at is null where r.name <> all(:names) limit 1",
        names=names,
    )
    if in_use:
        raise refused(f"Someone still works as {in_use.name}. Give them another role first.")
    await context.tx.run(
        "delete from identity.person_roles where role_id in (select id from identity.roles where name <> all(:names))",
        names=names,
    )
    await context.tx.run("delete from identity.roles where name <> all(:names)", names=names)
    await context.tx.run_each(
        "insert into identity.roles (id, restaurant_id, name, position) values (:id, :restaurant, :name, :position)"
        " on conflict (restaurant_id, name) do update set position = excluded.position",
        [
            {"id": uuid7(), "restaurant": context.restaurant_id, "name": name, "position": position}
            for position, name in enumerate(names)
        ],
    )
    await context.tx.run("delete from identity.role_rights where restaurant_id = :id", id=context.restaurant_id)
    rights = []
    for role, ticked in wanted:
        codes: dict[str, bool] = {}
        for name, code, limited in RIGHT_NAMES:
            if name in ticked:
                codes[code] = limited and codes.get(code, True)
        rights += [{"role": role, "code": code, "limited": limited} for code, limited in codes.items()]
    await context.tx.run_each(
        "insert into identity.role_rights (restaurant_id, role_id, right_code, limited)"
        " select restaurant_id, id, :code, :limited from identity.roles where name = :role",
        rights,
    )
    if not quietly:
        changed = {name: sorted(ticked) for name, ticked in wanted if before.get(name) != ticked}
        old = {name: sorted(before[name]) for name in changed if name in before}
        await audit.note(context, "roles.changed", before=dict(old), after=dict(changed))


async def rights_of(context: Context, person: UUID) -> dict[str, bool]:
    """Each right that this person has here, and whether it is limited. An owner may do everything."""
    rows = await context.tx.all(
        "select x.right_code, x.limited from identity.person_roles r join identity.role_rights x on x.role_id = r.role_id"
        " where r.person_id = :person and r.outlet_id = :outlet"
        " union all select x.code, false from identity.rights x where exists"
        " (select from identity.memberships m where m.person_id = :person and m.kind = 'owner' and m.ended_at is null)",
        person=person, outlet=context.outlet,
    )  # fmt: skip
    return {row.right_code: row.limited for row in rows}


# ---------- people
async def people_at(context: Context, outlet: UUID, right: str | None = None) -> Sequence[Row[Any]]:
    """Everyone who works at an outlet, or only those with a right."""
    return await context.tx.all(
        "select p.id, p.name, p.title, p.mobile, p.created_at from identity.people p"
        " join identity.person_roles r on r.person_id = p.id and r.outlet_id = :outlet"
        " where p.archived_at is null and (cast(:right as text) is null or exists"
        " (select from identity.role_rights x where x.role_id = r.role_id and x.right_code = :right))"
        " order by p.created_at, p.id",
        outlet=outlet, right=right,
    )  # fmt: skip


async def everyone(context: Context) -> Sequence[Row[Any]]:
    """Of all outlets, by name. Those who left come last."""
    return await context.tx.all(
        "select id, name from identity.people where name <> '' order by archived_at is not null, name, id"
    )


async def team(
    context: Context, outlet: UUID, zone: str, day_ends: time, since: date | None, also: Sequence[UUID]
) -> Sequence[Row[Any]]:
    """Everyone who works at an outlet, with `joined_on` and `left_on`. With `since`, also those who left on that day or later.
    `also` names others, wherever they work now."""
    return await context.tx.all(
        "select * from (select p.id, p.name, p.title, p.mobile, p.created_at,"
        " coalesce(p.joined_on, (p.created_at at time zone :zone - cast(:ends as interval))::date) as joined_on,"
        " (p.archived_at at time zone :zone - cast(:ends as interval))::date as left_on,"
        " exists (select from identity.person_roles r where r.person_id = p.id and r.outlet_id = :outlet) as is_here from identity.people p) x"
        " where (x.is_here and (x.left_on is null or x.left_on >= :since)) or x.id = any(:also) order by x.created_at, x.id",
        outlet=outlet, zone=zone, ends=timedelta(hours=day_ends.hour, minutes=day_ends.minute), since=since, also=list(also),
    )  # fmt: skip


async def owners_with_pin(context: Context) -> Sequence[Row[Any]]:
    return await context.tx.all(
        "select p.id, p.name, p.title, p.mobile from identity.people p join identity.memberships m on m.person_id = p.id"
        " where m.kind = 'owner' and m.ended_at is null and p.pin_hash is not null order by m.created_at"
    )


async def names(context: Context, people: Sequence[UUID]) -> dict[UUID, str]:
    """Also of those who left."""
    rows = await context.tx.all("select id, name from identity.people where id = any(:ids)", ids=list(people))
    return {row.id: row.name for row in rows}


async def wants_buzz(context: Context, person: UUID) -> bool:
    return bool(await context.tx.value("select buzz from identity.people where id = :id", id=person))


async def set_buzz(context: Context, person: UUID, buzz: bool) -> None:
    await context.tx.run("update identity.people set buzz = :buzz where id = :id", id=person, buzz=buzz)


async def set_joined_on(context: Context, person: UUID, day: date) -> None:
    await context.tx.run("update identity.people set joined_on = :day where id = :id", id=person, day=day)


async def save_person(
    context: Context, person: UUID, outlet: UUID | None, name: str, title: str, mobile: str, pin: str | None
) -> None:
    """Adds a person, or changes them. Without a PIN they keep the old one, and without an outlet they stay where they are."""
    twin = await context.tx.value(
        "select name from identity.people where mobile = :mobile and mobile <> '' and id <> :id and archived_at is null",
        mobile=mobile, id=person,
    )  # fmt: skip
    if twin:
        raise refused(f"{twin} has this mobile number.")
    role = await context.tx.value("select id from identity.roles where name = :name", name=role_of(title))
    if role is None:
        raise refused(f"There is no role called {title}.")
    old = await context.tx.one(
        "select title, mobile, archived_at from identity.people where id = :id for update", id=person
    )
    if old is None and pin is None:
        raise refused("A new person needs a PIN.")
    if old and old.archived_at:
        raise refused("This person was removed. Add them as a new person.")
    if old and old.title == "Owner":
        raise not_allowed()
    at = await context.tx.value("select outlet_id from identity.person_roles where person_id = :id", id=person)
    every = [each for each, _ in await restaurants.outlets(context)]
    outlet = outlet or at or every[0]
    if outlet not in every:
        raise not_found("This outlet")
    pin_hash = await hash_pin(pin) if pin else None
    await context.tx.run(
        "insert into identity.people (id, restaurant_id, name, title, mobile, pin_hash)"
        " values (:id, :restaurant, :name, :title, :mobile, :pin)"
        " on conflict (id) do update set name = excluded.name, title = excluded.title, mobile = excluded.mobile,"
        " pin_hash = coalesce(excluded.pin_hash, people.pin_hash), version = people.version + 1",
        id=person, restaurant=context.restaurant_id, name=name, title=title, mobile=mobile, pin=pin_hash,
    )  # fmt: skip
    await context.tx.run(
        "insert into identity.person_roles (restaurant_id, person_id, outlet_id, role_id)"
        " values (:restaurant, :person, :outlet, :role)"
        " on conflict (person_id, outlet_id) do update set role_id = excluded.role_id",
        restaurant=context.restaurant_id, person=person, outlet=outlet, role=role,
    )  # fmt: skip
    if at and at != outlet:
        await _leave(context, person, at)
    if pin:
        await keep_for_devices(context, person, pin)
        await forget_tries(context, person)
    if old is None:
        await audit.note(context, "person.added", subject=person, after={"title": title})
    else:
        await _keep_access(context, person, title, new_mobile=mobile != old.mobile)
        if old.title != title:
            await audit.note(
                context, "person.role", subject=person, before={"title": old.title}, after={"title": title}
            )
        if pin:
            await audit.note(context, "person.pin", subject=person)


async def _leave(context: Context, person: UUID, outlet: UUID) -> None:
    """Someone works at one outlet. At the old one they are signed out at once."""
    await context.tx.run(
        "delete from identity.person_roles where person_id = :person and outlet_id = :outlet",
        person=person, outlet=outlet,
    )  # fmt: skip
    await context.tx.run(
        "update identity.sessions set ended_at = now() where person_id = :person and outlet_id = :outlet and ended_at is null",
        person=person, outlet=outlet,
    )  # fmt: skip


async def _keep_access(context: Context, person: UUID, title: str, *, new_mobile: bool) -> None:
    """Only a manager gets into the Back office, with the number that is saved now."""
    if person not in await owners.managers(context) or (title == "Manager" and not new_mobile):
        return
    await owners.shut_out(context, person)
    if title == "Manager":
        await owners.let_in(context, person)


async def set_pin(context: Context, person: UUID, pin: str) -> None:
    changed = await context.tx.run(
        "update identity.people set pin_hash = :pin, version = version + 1 where id = :id and archived_at is null",
        id=person, pin=await hash_pin(pin),
    )  # fmt: skip
    await keep_for_devices(context, person, pin)
    if not changed:
        raise not_found("This person")
    await forget_tries(context, person)
    await audit.note(context, "person.pin", subject=person)


async def change_own_pin(context: Context, old: str, new: str) -> PinCheck:
    """Whoever is signed in chooses a new one. The caller must save the transaction also when the old one is wrong."""
    if old == new:
        raise refused("This is your PIN now. Choose another one.")
    checked = await check(context, context.person_id, old)
    if checked.status == "ok":
        await set_pin(context, context.person_id, new)
    return checked


async def has_pin(context: Context, person: UUID) -> bool:
    return bool(await context.tx.value("select pin_hash is not null from identity.people where id = :id", id=person))


async def remove_person(context: Context, person: UUID) -> None:
    """The name stays for old bills. They are signed out everywhere at once."""
    gone = await context.tx.run(
        "update identity.people set archived_at = now(), pin_hash = null, pin_salt = null, pin_key = null, version = version + 1 where id = :id and archived_at is null"
        " and title <> 'Owner'",
        id=person,
    )
    if not gone:
        return  # Already removed.
    await owners.shut_out(context, person)
    await context.tx.run(
        "update identity.sessions set ended_at = now() where person_id = :id and ended_at is null", id=person
    )
    await audit.note(context, "person.removed", subject=person)


async def every_name(context: Context) -> list[str]:
    rows = await context.tx.all("select name from identity.people where archived_at is null")
    return [row.name for row in rows]
