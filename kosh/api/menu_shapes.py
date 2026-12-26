"""The menu in the Back office."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from kosh.api.shapes import Food, Name, Outlet, Paise, Shape, Text

type SoldOn = Literal["dine-in", "takeaway", "table-qr", "website"]
type GstRate = Literal["5%", "18%", "40%", "No GST"]
Hindi = Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)]
DishName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Price = Annotated[int, Field(gt=0, le=10_000_000)]


class Hours(Shape):
    """Hours after midnight. 26 is 2 am."""

    from_: Annotated[int, Field(alias="from", ge=0, le=23)]
    to: Annotated[int, Field(ge=1, le=30)]


class MenuSize(Shape):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    hindi: Hindi
    price: Price
    # By outlet. The others have the usual price.
    other_prices: dict[UUID, Price]


class DishDetails(Shape):
    code: Annotated[int, Field(ge=1, le=99_999)]
    letters: Annotated[str, Field(pattern=r"^[A-Z]{0,6}$")]
    name: DishName
    hindi: Hindi
    description: Text
    description_hindi: Text
    category: Name
    station: str
    gst: GstRate
    # The product code of packed goods, such as bottled water.
    hsn: Annotated[str, Field(pattern=r"^(\d{4,8})?$")]
    food: Food
    price: Annotated[int, Field(ge=0, le=10_000_000)]
    other_prices: dict[UUID, Price]
    not_at: list[UUID]
    sizes: Annotated[list[MenuSize], Field(max_length=10)]
    add_ons: list[UUID]
    sold_on: list[SoldOn]
    hours: Hours | None
    photo: UUID | None
    popular: bool


class MenuDish(DishDetails):
    id: UUID
    in_stock: bool


class CategoryDetails(Shape):
    name: Name
    hindi: Hindi
    gst: GstRate
    # Whether guests see it.
    shown: bool


class MenuCategory(CategoryDetails):
    dishes: int


class MenuAddOn(Shape):
    id: UUID
    name: str
    hindi: str
    price: int
    used_on: int
    # In this month.
    sold: int


class OfficeMenu(Shape):
    dishes: list[MenuDish]
    categories: list[MenuCategory]
    add_ons: list[MenuAddOn]
    stations: list[str]
    outlets: list[Outlet]
    # The rate of a new dish.
    usual_gst: GstRate


class DishStock(Shape):
    in_stock: bool


class SavedCategory(Shape):
    # The old name, or null for a new category.
    before: Name | None
    category: CategoryDetails


class CategoryMove(Shape):
    name: Name
    # Counted from 0.
    to: Annotated[int, Field(ge=0, le=1000)]


class CategoryName(Shape):
    name: Name


class AddOnDetails(Shape):
    name: Name
    hindi: Hindi
    price: Paise
    dishes: list[UUID]


class NewPrice(Shape):
    dish: UUID
    outlet: UUID
    price: Price


class Prices(Shape):
    prices: Annotated[list[NewPrice], Field(max_length=5000)]
    # Outlets that do not sell a dish, by dish.
    not_at: dict[UUID, list[UUID]]


class SavedFile(Shape):
    id: UUID
