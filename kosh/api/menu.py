"""The menu in the Back office, for the owner and for managers who may change it, and the photos of dishes for everyone."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Request, Response

from kosh import kitchen, menu, restaurants
from kosh.api import menu_shapes as shape
from kosh.api.access import office_right
from kosh.api.routing import changes, database_of, reads
from kosh.api.shapes import Outlet
from kosh.core import files
from kosh.core.context import Context
from kosh.core.problems import not_found
from kosh.core.times import now
from kosh.counter import here
from kosh.menu import editing

router = APIRouter()
may_edit = office_right("menu.edit")
# A photo never changes. A new one gets a new ID.
FOR_A_YEAR = {"Cache-Control": "public, max-age=31536000, immutable"}


@router.get("/office/menu")
@reads(may_edit)
async def get_office_menu(context: Context) -> shape.OfficeMenu:
    place = await here(context)
    return shape.OfficeMenu(
        dishes=[
            shape.MenuDish(
                **dish._asdict() | {
                    "id": dish_id, "in_stock": in_stock, "sizes": [shape.MenuSize(**size._asdict()) for size in dish.sizes],
                    "hours": shape.Hours(from_=dish.hours[0], to=dish.hours[1]) if dish.hours else None,
                }
            )
            for dish_id, dish, in_stock in await editing.every_dish(context, context.outlet_id)
        ],
        categories=[shape.MenuCategory(**row._asdict()) for row in await editing.categories(context)],
        add_ons=[shape.MenuAddOn(**row._asdict()) for row in await editing.add_ons(context, place.zone)],
        stations=await kitchen.stations(context),
        outlets=[Outlet(id=outlet, name=name) for outlet, name in await restaurants.outlets(context)],
        usual_gst=menu.food_rate(place.details.gst_on_food),
    )  # fmt: skip


# ---------- dishes
@router.put("/office/dishes/{dish}", status_code=204)
@changes(may_edit)
async def save_dish(context: Context, dish: UUID, body: shape.DishDetails) -> None:
    values = {name: getattr(body, name) for name in editing.Dish._fields}
    values["sizes"] = [editing.Size(**dict(size)) for size in body.sizes]
    values["hours"] = (body.hours.from_, body.hours.to) if body.hours else None
    await editing.save_dish(context, dish, editing.Dish(**values))
    context.changed("menu", "setup")


@router.delete("/office/dishes/{dish}", status_code=204)
@changes(may_edit)
async def delete_dish(context: Context, dish: UUID) -> None:
    await menu.remove_dish(context, dish)
    context.changed("menu", "setup")


@router.put("/office/dishes/{dish}/stock", status_code=204)
@changes(may_edit)
async def set_dish_stock(context: Context, dish: UUID, body: shape.DishStock) -> None:
    """At the outlet that the Back office looks at."""
    code: int | None = await context.tx.value("select code from menu.dishes where id = :id", id=dish)
    if code is None:
        raise not_found("This dish")
    await menu.set_out(context, context.outlet_id, code, None if body.in_stock else now(), None)
    context.changed("menu")


@router.put("/office/prices", status_code=204)
@changes(may_edit)
async def save_prices(context: Context, body: shape.Prices) -> None:
    prices = [editing.Price(each.dish, each.outlet, each.price) for each in body.prices]
    await editing.save_prices(context, prices, body.not_at)
    context.changed("menu", "setup")


# ---------- categories
@router.put("/office/categories", status_code=204)
@changes(may_edit)
async def save_category(context: Context, body: shape.SavedCategory) -> None:
    await editing.save_category(context, body.before, **dict(body.category))
    context.changed("menu", "setup")


@router.put("/office/categories/place", status_code=204)
@changes(may_edit)
async def move_category(context: Context, body: shape.CategoryMove) -> None:
    await editing.move_category(context, body.name, body.to)
    context.changed("menu")


@router.post("/office/categories/removal", status_code=204)
@changes(may_edit)
async def delete_category(context: Context, body: shape.CategoryName) -> None:
    await editing.remove_category(context, body.name)
    context.changed("menu")


# ---------- add-ons
@router.put("/office/add-ons/{add_on}", status_code=204)
@changes(may_edit)
async def save_add_on(context: Context, add_on: UUID, body: shape.AddOnDetails) -> None:
    await editing.save_add_on(context, add_on, **dict(body))
    context.changed("menu")


@router.delete("/office/add-ons/{add_on}", status_code=204)
@changes(may_edit)
async def delete_add_on(context: Context, add_on: UUID) -> None:
    await editing.remove_add_on(context, add_on)
    context.changed("menu")


# ---------- photos
@router.post("/office/files")
@changes(may_edit)
async def add_photo(
    context: Context, body: Annotated[bytes, Body(media_type="application/octet-stream")]
) -> shape.SavedFile:
    """The photo itself, not a form. The dish keeps the ID once it is saved."""
    return shape.SavedFile(id=await files.add(context, "dish-photo", body))


@router.get("/files/{file}", response_class=Response)
async def get_file(request: Request, file: UUID, small: bool = False) -> Response:
    """For everyone who has the menu open. Lists ask for the small one. The database is free again while the file is on its way."""
    async with database_of(request).transaction() as tx:
        content_type = await files.type_of(tx, file)
    content = await files.read(file, is_small=small) if content_type else None
    if content is None:
        raise not_found("This photo")
    return Response(content, media_type=files.SMALL_TYPE if small else content_type, headers=FOR_A_YEAR)
