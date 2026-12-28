"""Dishes, categories, prices and GST rates."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core import audit, files
from kosh.core.context import Context
from kosh.core.problems import not_found
from kosh.menu.letters import letters_for

# Whole percent. Half of it is CGST and half SGST.
GST_RATES = {"5%": 5, "18%": 18, "40%": 40, "No GST": 0}
FIRST_CODE = 101
# Where guests order themselves. Without one it is the counter or a captain.
type Channel = Literal["table-qr", "website"]
# Some dishes are only sold at certain hours. "ever" is for what a till sold before the menu changed.
type When = Literal["now", "any-time", "ever"]


def food_rate(gst_on_food: str) -> str:
    """The rate of a new dish."""
    return "18%" if gst_on_food == "18" else "5%"


async def add_usual_taxes(context: Context) -> None:
    profiles = [
        {"id": uuid7(), "restaurant": context.restaurant_id, "name": name, "position": position}
        for position, name in enumerate(GST_RATES)
    ]
    await context.tx.run_each(
        "insert into menu.tax_profiles (id, restaurant_id, name, position) values (:id, :restaurant, :name, :position)",
        profiles,
    )
    await context.tx.run_each(
        "insert into menu.tax_rates (id, restaurant_id, tax_profile_id, kind, rate, starts_on)"
        " values (:id, :restaurant, :profile, :kind, :rate, date '2017-07-01')",
        [
            {"id": uuid7(), "restaurant": context.restaurant_id, "profile": profile["id"], "kind": kind, "rate": percent * 50}
            for profile, percent in zip(profiles, GST_RATES.values(), strict=True)
            for kind in ("cgst", "sgst")
            if percent
        ],
    )  # fmt: skip


async def change_food_rate(context: Context, before: str, after: str) -> None:
    """Dishes and categories at the old rate for food get the new one. Those with a rate of their own keep it."""
    if food_rate(before) == food_rate(after):
        return
    for table in ("dishes", "categories"):
        await context.tx.run(
            f"update menu.{table} set tax_profile_id = (select id from menu.tax_profiles where name = :after)"  # noqa: S608
            " where tax_profile_id = (select id from menu.tax_profiles where name = :before)",
            before=food_rate(before), after=food_rate(after),
        )  # fmt: skip


async def dishes(context: Context) -> Sequence[Row[Any]]:
    """Every dish with its usual price, in the order they were added."""
    return await context.tx.all(
        "select d.id, d.name, c.name as category, d.food, p.price from menu.dishes d"
        " join menu.categories c on c.id = d.category_id"
        " left join menu.dish_prices p on p.dish_id = d.id and p.size_id is null and p.outlet_id is null and p.channel is null"
        " where d.archived_at is null order by d.created_at, d.code"
    )


async def hindi_names(context: Context, codes: Sequence[int]) -> dict[str, str]:
    """The Hindi name of each of these dishes that has one."""
    rows = await context.tx.all(
        "select name, name_hindi from menu.dishes where code = any(:codes) and name_hindi <> ''", codes=list(codes)
    )
    return {row.name: row.name_hindi for row in rows}


async def add_dish(
    context: Context, dish: UUID, *, name: str, category: str, price: int, food: str, gst: str, station: str
) -> None:
    """Fills in what Kosh can work out: the number, the letters, and the category if it is new."""
    if await context.tx.value("select 1 from menu.dishes where id = :id", id=dish):
        return
    # Two dishes added at once must not get the same number.
    await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 1))", id=str(context.restaurant_id))
    others = await context.tx.all("select code, letters from menu.dishes where archived_at is null")
    code = max((row.code for row in others), default=FIRST_CODE - 1) + 1
    category_id = await category_called(context, category, gst)
    await context.tx.run(
        "insert into menu.dishes (id, restaurant_id, code, letters, name, category_id, station_id, tax_profile_id, food)"
        " values (:id, :restaurant, :code, :letters, :name, :category, (select id from kitchen.stations where name = :station),"
        " (select id from menu.tax_profiles where name = :gst), :food)",
        id=dish, restaurant=context.restaurant_id, code=max(code, FIRST_CODE), name=name, category=category_id,
        letters=letters_for(name, {row.letters for row in others}), station=station, gst=gst, food=food,
    )  # fmt: skip
    await context.tx.run(
        "insert into menu.dish_prices (id, restaurant_id, dish_id, price) values (:id, :restaurant, :dish, :price)",
        id=uuid7(), restaurant=context.restaurant_id, dish=dish, price=price,
    )  # fmt: skip


async def category_called(context: Context, name: str, gst: str) -> UUID:
    """Makes it if it is not there yet."""
    category: UUID = await context.tx.value(
        "insert into menu.categories (id, restaurant_id, name, position, tax_profile_id) values (:id, :restaurant, :name,"
        " (select coalesce(max(position), 0) + 1 from menu.categories), (select id from menu.tax_profiles where name = :gst))"
        " on conflict (restaurant_id, name) where archived_at is null do update set name = excluded.name returning id",
        id=uuid7(), restaurant=context.restaurant_id, name=name, gst=gst,
    )  # fmt: skip
    return category


async def remove_dish(context: Context, dish: UUID) -> None:
    """Old bills still find it."""
    row = await context.tx.one(
        "select name, photo_id from menu.dishes where id = :id and archived_at is null for update", id=dish
    )
    if row is None:
        return
    await context.tx.run(
        "update menu.dishes set archived_at = now(), photo_id = null, version = version + 1 where id = :id", id=dish
    )
    if row.photo_id:
        await files.remove(context, row.photo_id)
    await audit.note(context, "dish.removed", subject=dish, before={"dish": row.name})


async def counts(context: Context, outlet: UUID) -> tuple[int, int]:
    """How many dishes there are, and how many of them are out of stock at this outlet."""
    row = await context.tx.one(
        "select count(*) as dishes, count(*) filter (where o.out_since is not null and coalesce(o.out_until > now(), true)) as out"
        " from menu.dishes d left join menu.dish_outlets o on o.dish_id = d.id and o.outlet_id = :outlet"
        " where d.archived_at is null",
        outlet=outlet,
    )
    return (row.dishes, row.out) if row else (0, 0)


async def set_out(context: Context, outlet: UUID, code: int, since: datetime | None, until: datetime | None) -> None:
    """Out of stock at this outlet until a time, or until someone says that it is back."""
    changed = await context.tx.run(
        "insert into menu.dish_outlets (restaurant_id, dish_id, outlet_id, out_since, out_until)"
        " select restaurant_id, id, :outlet, :since, :until from menu.dishes where code = :code and archived_at is null"
        " on conflict (dish_id, outlet_id) do update set out_since = excluded.out_since, out_until = excluded.out_until",
        outlet=outlet, code=code, since=since, until=until,
    )  # fmt: skip
    if not changed:
        raise not_found("This dish")


async def price_changed(context: Context, dish: UUID) -> bool:
    """Whether its price changed lately, so that a till without a connection may still have the old one."""
    return bool(
        await context.tx.value(
            "select exists (select from core.audit_log where action = 'price.changed' and subject_id = :dish and at > now() - interval '30 days')",
            dish=dish,
        )
    )  # fmt: skip


async def sold_dish(
    context: Context, outlet: UUID, code: int, time_zone: str, *, with_gst: bool, channel: Channel | None = None, when: When = "now"
) -> Row[Any] | None:  # fmt: skip
    rows = await sold_now(context, outlet, time_zone, with_gst=with_gst, code=code, channel=channel, when=when)
    return rows[0] if rows else None


async def sold_now(
    context: Context,
    outlet: UUID,
    time_zone: str,
    *,
    with_gst: bool,
    code: int | None = None,
    channel: Channel | None = None,
    when: When = "now",
) -> Sequence[Row[Any]]:
    """What the counter and the captains, or guests on a channel, can order now, in menu order. With a code, only that dish.
    "ever" also finds what is no longer on the menu."""
    return await context.tx.all(
        """
        with price as (
          -- A price for this outlet counts before one for everywhere.
          select distinct on (dish_id, size_id) dish_id, size_id, price from menu.dish_prices
          where channel is null and (outlet_id is null or outlet_id = :outlet)
          order by dish_id, size_id, outlet_id nulls last
        ), rate as (
          select tax_profile_id, sum(rate) as rate from menu.tax_rates
          where kind in ('cgst', 'sgst') and starts_on <= current_date and coalesce(ends_on >= current_date, true)
          group by tax_profile_id
        )
        select d.id, d.code, d.letters, d.name, d.name_hindi, d.hsn, c.name as category,
          c.name_hindi as category_hindi, d.description, d.description_hindi, d.photo_id, d.food, s.name as station, d.is_popular, d.sold_from, d.sold_to,
          case when :with_gst then coalesce(rate.rate, 0) else 0 end as gst,
          (select price from price where price.dish_id = d.id and price.size_id is null) as price,
          case when coalesce(o.out_until > now(), true) then o.out_since end as out_since,
          case when o.out_until > now() then o.out_until end as out_until,
          coalesce((select jsonb_agg(jsonb_build_object('name', z.name, 'price', price.price, 'hindi', z.name_hindi) order by z.position)
            from menu.dish_sizes z join price on price.size_id = z.id where z.dish_id = d.id), '[]') as sizes,
          coalesce((select jsonb_agg(jsonb_build_object('name', a.name, 'price', a.price, 'hindi', a.name_hindi) order by g.position, a.position)
            from menu.dish_add_on_groups dg join menu.add_on_groups g on g.id = dg.group_id join menu.add_ons a on a.group_id = g.id
            where dg.dish_id = d.id), '[]') as add_ons
        from menu.dishes d
        join menu.categories c on c.id = d.category_id and (c.shown or not :for_guests)
        join kitchen.stations s on s.id = d.station_id
        left join rate on rate.tax_profile_id = d.tax_profile_id
        left join menu.dish_outlets o on o.dish_id = d.id and o.outlet_id = :outlet
        where (cast(:code as integer) is null or d.code = :code)
          and (:when = 'ever' or (d.archived_at is null and coalesce(o.is_sold, true) and d.sold_on && :channels))
          and (:when <> 'now' or d.sold_from is null or extract(hour from now() at time zone :zone) >= d.sold_from
            and extract(hour from now() at time zone :zone) < d.sold_to
            -- "Until 26" is 2 am.
            or extract(hour from now() at time zone :zone) + 24 < d.sold_to)
        order by d.archived_at is not null, c.position, d.code
        """,
        outlet=outlet, zone=time_zone, when=when, with_gst=with_gst, code=code, for_guests=channel is not None, channels=[channel] if channel else ["dine-in", "takeaway"],
    )  # fmt: skip
