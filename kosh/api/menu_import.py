"""Reading a menu from photos, a PDF or a sheet in the Back office. Someone checks the dishes before they are saved."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Query
from pydantic import Field

from kosh import menu
from kosh.api.access import office_right
from kosh.api.menu_shapes import DishName, Price
from kosh.api.routing import changes, reads
from kosh.api.shapes import Food, Name, Shape
from kosh.assistant import cooking
from kosh.core.context import Context
from kosh.counter import here
from kosh.menu import importing

router = APIRouter(prefix="/office/menu/import")
may_edit = office_right("menu.edit")
type FileName = Annotated[str, Query(min_length=1, max_length=200)]
type Content = Annotated[bytes, Body(media_type="application/octet-stream")]


class ReadSize(Shape):
    name: Annotated[str, Field(min_length=1, max_length=40)]
    price: Price


class CheckedDish(Shape):
    id: UUID
    name: DishName
    category: Name
    food: Food
    price: Price
    sizes: Annotated[list[ReadSize], Field(max_length=10)]


class ReadDish(Shape):
    id: UUID
    name: str
    category: str
    food: Food
    # Null if it is not clear.
    price: int | None
    sizes: list[ReadSize]
    # Why it needs a look.
    check: str | None
    # The name of its page.
    page: str


class ImportPage(Shape):
    name: str
    kind: Literal["photo", "pdf", "sheet"]
    status: Literal["waiting", "reading", "done", "blurry"]
    dishes: int
    # Why it was not read, if the photo is not to blame.
    problem: str | None


class MenuImport(Shape):
    pages: list[ImportPage]
    # Not on the menu yet.
    dishes: list[ReadDish]


class SavedDishes(Shape):
    added: int
    changed: int


class ToSave(Shape):
    dishes: Annotated[list[CheckedDish], Field(max_length=importing.MOST_DISHES)]
    # The others stay to be checked.
    goes_on: bool


@router.get("")
@reads(may_edit)
async def get_menu_import(context: Context) -> MenuImport | None:
    """Null if no menu is being read."""
    found = await importing.current(context)
    if found is None:
        return None
    _, pages, dishes = found
    kinds: dict[str, Literal["pdf", "sheet"]] = {"application/pdf": "pdf", "text/csv": "sheet"}
    return MenuImport(
        pages=[
            ImportPage(name=page.name, kind=kinds.get(page.content_type, "photo"), status=page.state, dishes=len(page.dishes), problem=page.problem)
            for page in pages
        ],
        dishes=[
            ReadDish(
                id=UUID(dish.id), name=dish.name, category=dish.category, food=dish.food, price=dish.price, check=dish.check, page=page,
                sizes=[ReadSize(name=name, price=price) for name, price in dish.sizes],
            )
            for page, dish in dishes
        ],
    )  # fmt: skip


@router.post("/files", status_code=204)
@changes(may_edit)
async def add_menu_file(context: Context, name: FileName, body: Content) -> None:
    """The file itself, not a form."""
    await importing.add_file(context, name, body)


@router.put("/page", status_code=204)
@changes(may_edit)
async def replace_menu_page(context: Context, name: FileName, body: Content) -> None:
    await importing.replace_page(context, name, body)


@router.delete("", status_code=204)
@changes(may_edit)
async def stop_menu_import(context: Context) -> None:
    await importing.stop(context)


@router.post("/save")
@changes(may_edit)
async def save_menu_import(context: Context, body: ToSave) -> SavedDishes:
    dishes = [
        importing.ReadDish(
            id=str(dish.id), name=dish.name, category=dish.category, food=dish.food, price=dish.price,
            sizes=[(size.name, size.price) for size in dish.sizes],
        )
        for dish in body.dishes
    ]  # fmt: skip
    usual = menu.food_rate((await here(context)).details.gst_on_food)
    added, changed = await importing.save(context, dishes, usual, goes_on=body.goes_on)
    if not body.goes_on:
        await cooking.ask(context)
    return SavedDishes(added=added, changed=changed)
