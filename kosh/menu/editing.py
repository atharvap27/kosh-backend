"""Changing the menu in the Back office. It belongs to the whole restaurant: outlets differ only in prices, in what they sell,
and in what they have run out of. The price at the first outlet is the usual price, which outlets without their own use too.
"""

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh import restaurants
from kosh.core import audit, files
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.menu import category_called

# A price by size and outlet. No size is the dish itself, no outlet is the usual price.
type Prices = dict[tuple[str, UUID | None], int]


class Size(NamedTuple):
    name: str
    hindi: str
    price: int
    other_prices: Mapping[UUID, int]


class Dish(NamedTuple):
    code: int
    letters: str
    name: str
    hindi: str
    description: str
    description_hindi: str
    category: str
    station: str
    gst: str
    hsn: str
    food: str
    price: int
    other_prices: Mapping[UUID, int]
    not_at: Collection[UUID]
    sizes: Sequence[Size]
    add_ons: Collection[UUID]
    sold_on: Collection[str]
    # Hours after midnight, or null for all day.
    hours: tuple[int, int] | None
    photo: UUID | None
    popular: bool

    def price_at(self, outlet: UUID) -> int:
        """Of the first size, if it has sizes."""
        priced = self.sizes[0] if self.sizes else self
        return priced.other_prices.get(outlet, priced.price)


class Price(NamedTuple):
    dish: UUID
    outlet: UUID
    price: int


# ---------- what is there
async def every_dish(context: Context, outlet: UUID) -> list[tuple[UUID, Dish, bool]]:
    """In menu order, with whether this outlet has it in stock."""
    tx = context.tx
    rows = await tx.all(
        "select d.*, c.name as category, s.name as station, t.name as gst,"
        " o.out_since is null or coalesce(o.out_until <= now(), false) as in_stock"
        " from menu.dishes d join menu.categories c on c.id = d.category_id join kitchen.stations s on s.id = d.station_id"
        " join menu.tax_profiles t on t.id = d.tax_profile_id"
        " left join menu.dish_outlets o on o.dish_id = d.id and o.outlet_id = :outlet"
        " where d.archived_at is null order by c.position, d.code",
        outlet=outlet,
    )
    prices, others = {}, defaultdict[tuple[UUID, UUID | None], dict[UUID, int]](dict)
    for row in await tx.all("select dish_id, size_id, outlet_id, price from menu.dish_prices where channel is null"):
        if row.outlet_id is None:
            prices[row.dish_id, row.size_id] = row.price
        else:
            others[row.dish_id, row.size_id][row.outlet_id] = row.price
    sizes = _by_dish(await tx.all("select id, dish_id, name, name_hindi from menu.dish_sizes order by position"))
    not_at = _by_dish(await tx.all("select dish_id, outlet_id from menu.dish_outlets where not is_sold"))
    add_ons = _by_dish(
        await tx.all(
            "select dg.dish_id, a.id from menu.dish_add_on_groups dg join menu.add_on_groups g on g.id = dg.group_id"
            " join menu.add_ons a on a.group_id = g.id order by g.position, a.position"
        )
    )
    return [
        (row.id, Dish(
            code=row.code, letters=row.letters, name=row.name, hindi=row.name_hindi, description=row.description,
            description_hindi=row.description_hindi, category=row.category, station=row.station, gst=row.gst, hsn=row.hsn,
            food=row.food, price=prices.get((row.id, None), 0), other_prices=others[row.id, None],
            not_at=[each.outlet_id for each in not_at[row.id]], add_ons=[each.id for each in add_ons[row.id]],
            sizes=[Size(each.name, each.name_hindi, prices.get((row.id, each.id), 0), others[row.id, each.id]) for each in sizes[row.id]],
            sold_on=row.sold_on, hours=(row.sold_from, row.sold_to) if row.sold_from is not None else None,
            photo=row.photo_id, popular=row.is_popular,
        ), row.in_stock)
        for row in rows
    ]  # fmt: skip


def _by_dish(rows: Sequence[Row[Any]]) -> defaultdict[UUID, list[Row[Any]]]:
    found = defaultdict[UUID, list[Row[Any]]](list)
    for row in rows:
        found[row.dish_id].append(row)
    return found


async def categories(context: Context) -> Sequence[Row[Any]]:
    return await context.tx.all(
        "select c.name, c.name_hindi as hindi, t.name as gst, c.shown,"
        " (select count(*) from menu.dishes d where d.category_id = c.id and d.archived_at is null) as dishes"
        " from menu.categories c join menu.tax_profiles t on t.id = c.tax_profile_id where c.archived_at is null order by c.position"
    )


async def add_ons(context: Context, time_zone: str) -> Sequence[Row[Any]]:
    """With how often each was ordered in this month, at every outlet."""
    return await context.tx.all(
        "with sold as (select a.name, (sum(l.quantity) / 1000)::bigint as sold from orders.orders o"
        " join orders.order_lines l on l.order_id = o.id join orders.order_line_add_ons a on a.line_id = l.id"
        " where o.state in ('open', 'closed') and l.kitchen <> 'not-sent'"
        " and o.business_day >= date_trunc('month', now() at time zone :zone)::date group by a.name)"
        " select a.id, a.name, a.name_hindi as hindi, a.price, coalesce(sold.sold, 0) as sold,"
        " (select count(*) from menu.dish_add_on_groups dg join menu.dishes d on d.id = dg.dish_id"
        "  where dg.group_id = a.group_id and d.archived_at is null) as used_on"
        " from menu.add_ons a join menu.add_on_groups g on g.id = a.group_id left join sold on sold.name = a.name"
        " order by g.position, a.position",
        zone=time_zone,
    )


# ---------- dishes
async def save_dish(context: Context, dish: UUID, wanted: Dish) -> None:
    """Adds the dish, or changes it. The app makes the ID of a new one."""
    tx = context.tx
    await _lock(context)
    before = await tx.one("select name, description, photo_id, archived_at from menu.dishes where id = :id", id=dish)
    if before and before.archived_at:
        raise not_found("This dish")
    await _is_free(context, dish, wanted)
    outlets = await restaurants.outlets(context)
    if not {*wanted.not_at, *_outlets_in(wanted)} <= {outlet for outlet, _ in outlets}:
        raise not_found("An outlet")
    hindi = wanted.description_hindi if not before or before.description == wanted.description else ""
    values = {
        "code": wanted.code, "letters": wanted.letters, "name": wanted.name, "name_hindi": wanted.hindi,
        "description": wanted.description, "description_hindi": hindi, "hsn": wanted.hsn, "food": wanted.food,
        "category_id": await category_called(context, wanted.category, wanted.gst),
        "station_id": await _named(context, "kitchen.stations", wanted.station, "This kitchen station"),
        "tax_profile_id": await _named(context, "menu.tax_profiles", wanted.gst, "This GST rate"),
        "sold_on": list(wanted.sold_on), "sold_from": wanted.hours and wanted.hours[0], "sold_to": wanted.hours and wanted.hours[1],
        "is_popular": wanted.popular, "photo_id": await _photo(context, wanted.photo),
    }  # fmt: skip
    await tx.run(
        f"insert into menu.dishes (id, restaurant_id, {', '.join(values)}) values (:id, :restaurant, {', '.join(f':{name}' for name in values)})"  # noqa: S608
        f" on conflict (id) do update set {', '.join(f'{name} = excluded.{name}' for name in values)}, version = menu.dishes.version + 1",
        id=dish, restaurant=context.restaurant_id, **values,
    )  # fmt: skip
    if before and before.photo_id and before.photo_id != wanted.photo:
        await files.remove(context, before.photo_id)
    old = await _prices(context, [dish])
    await set_sizes_and_prices(context, dish, wanted, wanted.sizes)
    await _set_sold_at(context, dish, wanted.not_at)
    await _set_groups(context, dish, wanted.add_ons)
    if before is None:
        await audit.note(context, "dish.added", subject=dish, after={"dish": wanted.name})
    else:
        await _note_prices(context, outlets, {dish: wanted.name}, old, await _prices(context, [dish]))


async def _lock(context: Context) -> None:
    """Two people must not give the same number, or the same name, to two dishes."""
    await context.tx.run("select pg_advisory_xact_lock(hashtextextended(:id, 1))", id=str(context.restaurant_id))


async def _is_free(context: Context, dish: UUID, wanted: Dish) -> None:
    for other in await context.tx.all(
        "select code, letters, name from menu.dishes where id <> :id and archived_at is null"
        " and (code = :code or (letters <> '' and letters = :letters) or lower(name) = lower(:name))",
        id=dish, code=wanted.code, letters=wanted.letters, name=wanted.name,
    ):  # fmt: skip
        if other.code == wanted.code:
            raise refused(f"Code {other.code} belongs to {other.name}. Choose another code.")
        if other.name.lower() == wanted.name.lower():
            raise refused(f"You have a dish called {other.name} already.")
        raise refused(f"The letters {other.letters} belong to {other.name}. Choose others.")


def _outlets_in(wanted: Dish) -> set[UUID]:
    return {
        outlet for prices in (wanted.other_prices, *(size.other_prices for size in wanted.sizes)) for outlet in prices
    }


async def _named(context: Context, table: str, name: str, what: str) -> UUID:
    found: UUID | None = await context.tx.value(f"select id from {table} where name = :name", name=name)  # noqa: S608
    if found is None:
        raise not_found(what)
    return found


async def _photo(context: Context, photo: UUID | None) -> UUID | None:
    if photo and not await context.tx.value(
        "select 1 from core.files where id = :id and kind = 'dish-photo'", id=photo
    ):
        raise not_found("This photo")
    return photo


async def set_photo(context: Context, dish: UUID, photo: UUID | None) -> None:
    before = await context.tx.one("select photo_id from menu.dishes where id = :id and archived_at is null", id=dish)
    if before is None:
        raise not_found("This dish")
    await context.tx.run(
        "update menu.dishes set photo_id = :photo, version = version + 1 where id = :id",
        id=dish, photo=await _photo(context, photo),
    )  # fmt: skip
    if before.photo_id and before.photo_id != photo:
        await files.remove(context, before.photo_id)


async def set_sizes_and_prices(context: Context, dish: UUID, wanted: Dish | Size, wanted_sizes: Sequence[Size]) -> None:
    await context.tx.run("delete from menu.dish_prices where dish_id = :dish and channel is null", dish=dish)
    await context.tx.run("delete from menu.dish_sizes where dish_id = :dish", dish=dish)
    sizes = [
        {"id": uuid7(), "restaurant": context.restaurant_id, "dish": dish, "name": size.name, "hindi": size.hindi, "position": position}
        for position, size in enumerate(wanted_sizes, 1)
    ]  # fmt: skip
    await context.tx.run_each(
        "insert into menu.dish_sizes (id, restaurant_id, dish_id, name, name_hindi, position)"
        " values (:id, :restaurant, :dish, :name, :hindi, :position)",
        sizes,
    )
    # A dish with sizes also has the price of its first size.
    priced: list[tuple[object, Dish | Size]] = [(None, wanted_sizes[0] if wanted_sizes else wanted)]
    priced += [(size["id"], each) for size, each in zip(sizes, wanted_sizes, strict=True)]
    await context.tx.run_each(
        "insert into menu.dish_prices (id, restaurant_id, dish_id, size_id, outlet_id, price)"
        " values (:id, :restaurant, :dish, :size, :outlet, :price)",
        [
            {"id": uuid7(), "restaurant": context.restaurant_id, "dish": dish, "size": size, "outlet": outlet, "price": price}
            for size, each in priced
            for outlet, price in [(None, each.price), *each.other_prices.items()]
        ],
    )  # fmt: skip


async def _set_sold_at(context: Context, dish: UUID, not_at: Collection[UUID]) -> None:
    await context.tx.run(
        "insert into menu.dish_outlets (restaurant_id, dish_id, outlet_id, is_sold)"
        " select restaurant_id, :dish, id, id <> all(cast(:not_at as uuid[])) from restaurants.outlets where archived_at is null"
        " on conflict (dish_id, outlet_id) do update set is_sold = excluded.is_sold",
        dish=dish, not_at=list(not_at),
    )  # fmt: skip


async def _set_groups(context: Context, dish: UUID, chosen: Collection[UUID]) -> None:
    await context.tx.run("delete from menu.dish_add_on_groups where dish_id = :dish", dish=dish)
    await context.tx.run(
        "insert into menu.dish_add_on_groups (restaurant_id, dish_id, group_id)"
        " select distinct restaurant_id, cast(:dish as uuid), group_id from menu.add_ons where id = any(:chosen)",
        dish=dish, chosen=list(chosen),
    )  # fmt: skip


# ---------- prices
async def _prices(context: Context, dishes: Collection[UUID]) -> dict[UUID, Prices]:
    found: dict[UUID, Prices] = {dish: {} for dish in dishes}
    for row in await context.tx.all(
        "select p.dish_id, coalesce(z.name, '') as size, p.outlet_id, p.price from menu.dish_prices p"
        " left join menu.dish_sizes z on z.id = p.size_id where p.dish_id = any(:dishes) and p.channel is null"
        # The price of the dish itself says nothing when it has sizes.
        " and (p.size_id is not null or not exists (select from menu.dish_sizes s where s.dish_id = p.dish_id))"
        " order by z.position",
        dishes=list(dishes),
    ):
        found[row.dish_id][row.size, row.outlet_id] = row.price
    return found


async def _note_prices(
    context: Context, outlets: Sequence[tuple[UUID, str]], names: Mapping[UUID, str], old: Mapping[UUID, Prices], new: Mapping[UUID, Prices]
) -> None:  # fmt: skip
    """One line for each price that changed, or for all outlets together if they changed alike."""
    for dish, now in new.items():
        for size in dict.fromkeys(size for size, _ in now):
            changed = {}
            for outlet, where in outlets:
                before = old[dish].get((size, outlet), old[dish].get((size, None)))
                after = now.get((size, outlet), now.get((size, None)))
                if before != after:
                    changed[where] = (before, after)
            alike = len(changed) == len(outlets) and len(set(changed.values())) == 1
            for where, (before, after) in list(changed.items())[: 1 if alike else None]:
                await audit.note(
                    context, "price.changed", subject=dish, before={"price": before},
                    after={"price": after, "dish": f"{names[dish]} {size}".strip(), "where": "" if alike else f"at {where}"},
                )  # fmt: skip


async def save_prices(context: Context, prices: Sequence[Price], not_at: Mapping[UUID, Collection[UUID]]) -> None:
    """New prices of dishes, or of their first sizes, and which outlets do not sell a dish."""
    await _lock(context)
    ids = {price.dish for price in prices} | set(not_at)
    names = {
        row.id: row.name
        for row in await context.tx.all(
            "select id, name from menu.dishes where id = any(:ids) and archived_at is null", ids=list(ids)
        )
    }
    if names.keys() != ids:
        raise not_found("A dish")
    outlets = await restaurants.outlets(context)
    known = {outlet for outlet, _ in outlets}
    if not {price.outlet for price in prices} <= known or any(not set(each) <= known for each in not_at.values()):
        raise not_found("An outlet")
    old = await _prices(context, names)
    await context.tx.run_each(
        # Of a dish with sizes, the first size and the dish itself have the same price.
        "insert into menu.dish_prices (id, restaurant_id, dish_id, size_id, outlet_id, price)"
        " select gen_random_uuid(), :restaurant, :dish, size, :outlet, :price from (select cast(null as uuid) as size"
        "  union all (select id from menu.dish_sizes where dish_id = :dish order by position limit 1)) s"
        " on conflict (dish_id, size_id, outlet_id, channel) do update set price = excluded.price",
        [
            {"restaurant": context.restaurant_id, "dish": each.dish, "price": each.price,
             "outlet": None if each.outlet == outlets[0][0] else each.outlet}
            for each in prices
        ],
    )  # fmt: skip
    for dish, away in not_at.items():
        await _set_sold_at(context, dish, away)
    await _note_prices(context, outlets, names, old, await _prices(context, names))


# ---------- categories
async def save_category(context: Context, before: str | None, name: str, hindi: str, gst: str, shown: bool) -> None:
    """`before` is the old name, or null for a new category. The app knows categories by their names."""
    await _lock(context)
    if name != before and await _find_category(context, name):
        raise refused(f"There is a category called {name} already.")
    if before is None:
        category = await category_called(context, name, gst)
    else:
        category = await _category(context, before)
    rate = await _named(context, "menu.tax_profiles", gst, "This GST rate")
    # Only a new rate goes to its dishes. A dish with a rate of its own keeps it when just the name changes.
    await context.tx.run(
        "update menu.dishes set tax_profile_id = :rate, version = version + 1 where category_id = :id and archived_at is null"
        " and (select tax_profile_id from menu.categories where id = :id) <> :rate",
        id=category, rate=rate,
    )  # fmt: skip
    await context.tx.run(
        "update menu.categories set name = :name, name_hindi = :hindi, tax_profile_id = :rate, shown = :shown where id = :id",
        id=category, name=name, hindi=hindi, rate=rate, shown=shown,
    )  # fmt: skip


async def move_category(context: Context, name: str, to: int) -> None:
    """To another place, counted from 0."""
    await _lock(context)
    moved = await _category(context, name)
    rows = await context.tx.all("select id from menu.categories where archived_at is null order by position, name")
    order = [row.id for row in rows if row.id != moved]
    order.insert(to, moved)
    await context.tx.run_each(
        "update menu.categories set position = :position where id = :id",
        [{"id": category, "position": position} for position, category in enumerate(order, 1)],
    )


async def remove_category(context: Context, name: str) -> None:
    await _lock(context)
    category = await _category(context, name)
    if await context.tx.value(
        "select 1 from menu.dishes where category_id = :id and archived_at is null limit 1", id=category
    ):
        raise refused("Move its dishes to another category first.")
    await context.tx.run("update menu.categories set archived_at = now() where id = :id", id=category)


async def _find_category(context: Context, name: str) -> UUID | None:
    found: UUID | None = await context.tx.value(
        "select id from menu.categories where name = :name and archived_at is null", name=name
    )
    return found


async def _category(context: Context, name: str) -> UUID:
    category = await _find_category(context, name)
    if category is None:
        raise not_found("This category")
    return category


# ---------- add-ons
async def save_add_on(
    context: Context, add_on: UUID, name: str, hindi: str, price: int, dishes: Collection[UUID]
) -> None:
    """Each add-on is a group of its own. Groups with a choice come later."""
    group: UUID | None = await context.tx.value("select group_id from menu.add_ons where id = :id", id=add_on)
    if group is None:
        group = uuid7()
        await context.tx.run(
            "insert into menu.add_on_groups (id, restaurant_id, name, position, most)"
            " select :id, :restaurant, :name, coalesce(max(position), 0) + 1, 1 from menu.add_on_groups",
            id=group, restaurant=context.restaurant_id, name=name,
        )  # fmt: skip
    await context.tx.run(
        "insert into menu.add_ons (id, restaurant_id, group_id, name, name_hindi, price, position)"
        " values (:id, :restaurant, :group, :name, :hindi, :price, 1)"
        " on conflict (id) do update set name = excluded.name, name_hindi = excluded.name_hindi, price = excluded.price",
        id=add_on, restaurant=context.restaurant_id, group=group, name=name, hindi=hindi, price=price,
    )  # fmt: skip
    await context.tx.run("update menu.add_on_groups set name = :name where id = :id", id=group, name=name)
    await context.tx.run("delete from menu.dish_add_on_groups where group_id = :group", group=group)
    await context.tx.run(
        "insert into menu.dish_add_on_groups (restaurant_id, dish_id, group_id)"
        " select restaurant_id, id, :group from menu.dishes where id = any(:dishes) and archived_at is null",
        group=group, dishes=list(dishes),
    )  # fmt: skip


async def remove_add_on(context: Context, add_on: UUID) -> None:
    """Old bills keep it, because they have its name and price."""
    await context.tx.run(
        "delete from menu.add_on_groups where id = (select group_id from menu.add_ons where id = :id)", id=add_on
    )
