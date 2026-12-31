"""Photos that Kosh makes. The app asks, and looks again when the live channel says that something changed."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field, StringConstraints

from kosh.ai import pictures
from kosh.api.access import office_right
from kosh.api.routing import changes, reads
from kosh.api.shapes import Shape
from kosh.assistant import photographing
from kosh.core.context import Context
from kosh.core.problems import not_found
from kosh.menu import editing
from kosh.settings import get_settings

router = APIRouter()
may_edit, may_manage = office_right("menu.edit"), office_right("customers.manage")


class MadePhoto(Shape):
    id: UUID
    dish: UUID
    # "ready" waits for the owner's yes.
    state: Literal["waiting", "ready", "failed"]
    photo: UUID | None
    problem: str | None


class MadePhotos(Shape):
    is_connected: bool
    # A stand-in draws them, and nobody may take them for real photos.
    is_sample: bool
    left: int
    most_a_month: int
    photos: list[MadePhoto]


class DishesToShow(Shape):
    dishes: Annotated[list[UUID], Field(min_length=1, max_length=50)]


class DishPhoto(Shape):
    photo: UUID | None


class PosterPhotoWish(Shape):
    # Made by the app.
    id: UUID
    shows: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=600)]


class PosterPhoto(Shape):
    state: Literal["waiting", "ready", "failed"]
    photo: UUID | None
    problem: str | None


@router.get("/office/pictures")
@reads(may_edit)
async def get_made_photos(context: Context) -> MadePhotos:
    settings = get_settings()
    return MadePhotos(
        is_connected=settings.pictures != "none", is_sample=settings.pictures == "simulated",
        left=await pictures.left(context), most_a_month=settings.pictures_a_month,
        photos=[
            MadePhoto(id=row.id, dish=row.dish_id, state=row.state, photo=row.file_id, problem=row.problem)
            for row in await pictures.open_ones(context)
            if row.state in ("waiting", "ready", "failed")
        ],
    )  # fmt: skip


@router.post("/office/pictures", status_code=204)
@changes(may_edit)
async def make_photos(context: Context, body: DishesToShow) -> None:
    """They are there some seconds later, one after the other."""
    await photographing.ask_for_dishes(context, body.dishes)


@router.post("/office/pictures/{picture}/use", status_code=204)
@changes(may_edit)
async def use_photo(context: Context, picture: UUID) -> None:
    await photographing.use(context, picture)
    context.changed("menu")


@router.delete("/office/pictures/{picture}", status_code=204)
@changes(may_edit)
async def refuse_photo(context: Context, picture: UUID) -> None:
    await photographing.refuse(context, picture)
    context.changed("menu")


@router.put("/office/dishes/{dish}/photo", status_code=204)
@changes(may_edit)
async def set_dish_photo(context: Context, dish: UUID, body: DishPhoto) -> None:
    """An own photo, without the rest of the dish."""
    await editing.set_photo(context, dish, body.photo)
    context.changed("menu")


@router.post("/office/posts/pictures", status_code=204)
@changes(may_manage)
async def make_poster_photo(context: Context, body: PosterPhotoWish) -> None:
    await photographing.ask_for_poster(context, body.id, body.shows)


@router.get("/office/posts/pictures/{picture}")
@reads(may_manage)
async def get_poster_photo(context: Context, picture: UUID) -> PosterPhoto:
    row = await pictures.one(context, picture)
    if row.dish_id:
        raise not_found("This photo")
    return PosterPhoto(state=row.state, photo=row.file_id, problem=row.problem)
