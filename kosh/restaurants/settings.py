"""What the owner decides in Settings: the outlet and its hours, how a bill looks, and how guests may pay."""

import re
from collections.abc import Sequence
from datetime import time
from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.restaurants import save_place

# The days of each row must be one of these.
DAY_GROUPS = (
    ("Every day",),
    ("Monday to Thursday", "Friday to Sunday"),
    ("Monday to Friday", "Saturday and Sunday"),
)
AT_THE_TILL = {"upi", "cash", "card"}
# For the audit log. Mobile numbers stay out of it.
PRIVATE = {"z_report_to", "accountant_mobile", "phone"}


async def hours_rows(context: Context, outlet: UUID) -> Sequence[Row[Any]]:
    return await context.tx.all(
        "select days, opens, closes, last_pickup from restaurants.opening_hours where outlet_id = :outlet order by position",
        outlet=outlet,
    )


async def save_hours(context: Context, outlet: UUID, rows: Sequence[tuple[str, time, time, time]]) -> None:
    """Rows of days, opening, closing and the last pickup order. Hours after midnight belong to the evening before."""
    if tuple(days for days, *_ in rows) not in DAY_GROUPS:
        raise refused("Each day of the week needs its opening hours once.")
    for days, opens, closes, pickup in rows:
        if _after(pickup, opens) > _after(closes, opens):
            raise refused(f"{days}: the last pickup order is after closing time.")
    await context.tx.run("delete from restaurants.opening_hours where outlet_id = :outlet", outlet=outlet)
    await context.tx.run_each(
        "insert into restaurants.opening_hours (restaurant_id, outlet_id, position, days, opens, closes, last_pickup)"
        " values (:restaurant, :outlet, :position, :days, :opens, :closes, :pickup)",
        [
            {
                "restaurant": context.restaurant_id, "outlet": outlet, "position": position,
                "days": days, "opens": opens, "closes": closes, "pickup": pickup,
            }
            for position, (days, opens, closes, pickup) in enumerate(rows, 1)
        ],
    )  # fmt: skip


def _after(at: time, opens: time) -> int:
    """Minutes since midnight, a day more for a time after midnight."""
    minutes = at.hour * 60 + at.minute
    return minutes if at > opens else minutes + 24 * 60


async def save_outlet(
    context: Context, outlet: UUID, day_ends_at: time | None, google_link: str | None, **place: Any
) -> None:
    """`day_ends_at` is None if it follows the opening hours. Without a `google_link`, the old one stays."""
    before = await _lock(context, "outlets", "id", outlet)
    await save_place(context, outlet, without_gstin=not place["gstin"], **place)
    await context.tx.run(
        "update restaurants.outlets set day_ends_at = :ends, google_link = coalesce(:link, google_link) where id = :outlet",
        ends=day_ends_at, link=google_link, outlet=outlet,
    )  # fmt: skip
    await _note(context, outlet, before, await _lock(context, "outlets", "id", outlet))


async def save_bill(context: Context, outlet: UUID, **changed: Any) -> None:
    before = await _lock(context, "bill_settings", "outlet_id", outlet)
    if not changed["prefix"]:
        raise refused("Bill numbers need a beginning, such as KP/26-27/.")
    twin = await context.tx.value(
        "select o.name from restaurants.bill_settings b join restaurants.outlets o on o.id = b.outlet_id"
        " where b.outlet_id <> :outlet and regexp_replace(b.prefix, '[0-9]{2}-[0-9]{2}', '') = :same limit 1",
        outlet=outlet, same=re.sub(r"\d\d-\d\d", "", changed["prefix"]),
    )  # fmt: skip
    if twin is not None:
        raise refused(
            f"The bill numbers of {twin or 'your other outlet'} start like this too. Each outlet needs its own."
        )
    await _save(context, "bill_settings", outlet, changed)
    await _note(context, outlet, before, await _lock(context, "bill_settings", "outlet_id", outlet))


async def save_payments(context: Context, outlet: UUID, **changed: Any) -> None:
    ways = set(changed["ways_to_pay"])
    if not ways & AT_THE_TILL:
        raise refused("Keep at least one way to pay at the counter: UPI, cash or card.")
    if "upi" in ways and not changed["upi_id"]:
        raise refused("Enter your UPI ID first, so that the money reaches you.")
    if "later" in ways and not changed["later_limit"]:
        raise refused("Enter how much one customer can owe first.")
    before = await _lock(context, "outlet_settings", "outlet_id", outlet)
    await _save(context, "outlet_settings", outlet, changed)
    await _note(context, outlet, before, await _lock(context, "outlet_settings", "outlet_id", outlet))


async def save_first_payments(context: Context, outlet: UUID, upi_id: str, google_link: str) -> None:
    """While setting up. With a UPI ID guests can pay by UPI, and without one they cannot."""
    before = await payments(context, outlet)
    ways = [way for way in before.ways_to_pay if way != "upi"] + (["upi"] if upi_id else [])
    await save_payments(context, outlet, ways_to_pay=ways or ["cash"], upi_id=upi_id, later_limit=before.later_limit)
    old = await _lock(context, "outlets", "id", outlet)
    await context.tx.run(
        "update restaurants.outlets set google_link = :link where id = :outlet", link=google_link, outlet=outlet
    )
    await _note(context, outlet, old, await _lock(context, "outlets", "id", outlet))


async def payments(context: Context, outlet: UUID) -> Row[Any]:
    return await _lock(context, "outlet_settings", "outlet_id", outlet)


async def _lock(context: Context, table: str, key: str, outlet: UUID) -> Row[Any]:
    row = await context.tx.one(f"select * from restaurants.{table} where {key} = :outlet for update", outlet=outlet)  # noqa: S608
    if row is None:
        raise not_found("This outlet")
    return row


async def _save(context: Context, table: str, outlet: UUID, changed: dict[str, Any]) -> None:
    columns = ", ".join(f"{name} = :{name}" for name in changed)
    await context.tx.run(
        f"update restaurants.{table} set {columns}, version = version + 1 where outlet_id = :outlet",  # noqa: S608
        outlet=outlet, **changed,
    )  # fmt: skip


async def _note(context: Context, outlet: UUID, before: Row[Any], after: Row[Any]) -> None:
    old, new = before._asdict(), after._asdict()
    changed = [name for name in new if new[name] != old[name] and name != "version"]
    if changed:
        await audit.note(
            context, "settings.changed", subject=outlet,
            before={name: _shown(name, old[name]) for name in changed}, after={name: _shown(name, new[name]) for name in changed},
        )  # fmt: skip


def _shown(name: str, value: Any) -> object:
    if name in PRIVATE:
        return "set" if value else ""
    return value if isinstance(value, bool | int | list) or value is None else str(value)


# ---------- the plan
async def plan(context: Context, outlet: UUID) -> Row[Any]:
    row = await context.tx.one(
        "select p.code, p.name, p.price, p.contents, s.starts_on,"
        " (select count(*) from restaurants.outlets where archived_at is null) as outlets"
        " from restaurants.subscriptions s join restaurants.plans p on p.code = s.plan where s.outlet_id = :outlet and s.ends_on is null",
        outlet=outlet,
    )
    if row is None:
        raise not_found("Your plan")
    return row


async def change_plan(context: Context, name: str) -> None:
    """For every outlet, from today. The history of plans stays."""
    code = await context.tx.value("select code from restaurants.plans where name = :name and price > 0", name=name)
    if code is None:
        raise refused("There is no plan with this name.")
    outlets = await context.tx.all("select id from restaurants.outlets where archived_at is null for update")
    if code == "one" and len(outlets) > 1:
        raise refused(f"You have {len(outlets)} outlets, so this plan is too small.")
    await context.tx.run("update restaurants.subscriptions set ends_on = current_date where ends_on is null")
    await context.tx.run_each(
        "insert into restaurants.subscriptions (id, restaurant_id, outlet_id, plan, starts_on)"
        " values (:id, :restaurant, :outlet, :plan, current_date)",
        [{"id": uuid7(), "restaurant": context.restaurant_id, "outlet": row.id, "plan": code} for row in outlets],
    )
    await audit.note(context, "plan.changed", after={"plan": name})
