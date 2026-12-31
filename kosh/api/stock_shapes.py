"""Stock, recipes, suppliers and purchase orders. All quantities are thousandths of the item's unit."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from kosh.api.shapes import Line, Mobile, Name, Paise, Shape, Text

type Unit = Literal["kg", "litre", "pieces"]
type Payment = Literal["later", "cash", "upi", "bank"]
type OrderStatus = Literal["draft", "sent", "confirmed", "received", "cancelled"]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)]
Quantity = Annotated[int, Field(ge=0, le=10**9)]
SomeQuantity = Annotated[int, Field(gt=0, le=10**9)]


class StockItem(Shape):
    id: UUID
    name: str
    unit: Unit
    kind: str
    place: str
    quantity: int
    # Of one unit.
    price: int
    price_before: int
    supplier_id: UUID | None
    supplier: str
    # Null if that is far away, or nobody can know.
    runs_out_at: int | None
    # Dishes use it, but Kosh has not seen enough days.
    is_learning: bool
    urgency: Literal["bad", "warn", "good"]
    used_each_day: int
    usual_order: int
    # Zero unless it has to be ordered now.
    suggested: int
    # Ordered and not here yet.
    coming: int


class StockMove(Shape):
    at: int
    kind: Literal["opening", "delivery", "use", "cancelled", "waste", "count", "adjust", "below-zero"]
    # Such as "Spilled", or the name of the supplier.
    reason: str
    # How many dishes use it, for "use".
    dishes: int
    change: int
    left: int
    by: str


class DayUse(Shape):
    day: date
    used: int


class StockDetail(Shape):
    item: StockItem
    # The last seven days.
    days: list[DayUse]
    # The newest first.
    moves: list[StockMove]


class NewStockItem(Shape):
    id: UUID
    name: Name
    unit: Unit
    kind: Short
    place: Short
    quantity: Quantity
    price: Paise
    supplier_id: UUID | None


class NewStockItems(Shape):
    items: Annotated[list[NewStockItem], Field(min_length=1, max_length=1000)]


class StockAdjustment(Shape):
    there_is: Quantity
    reason: Reason


class CountLine(Shape):
    item: StockItem
    # What was typed so far, or null.
    counted: int | None
    reason: str


class CountedLine(Shape):
    counted: Quantity | None
    reason: Reason


class ItemQuantity(Shape):
    item_id: UUID
    quantity: SomeQuantity


class RunOut(Shape):
    item_id: UUID
    at: int | None


# ---------- thrown away
class Wastage(Shape):
    id: UUID
    at: int
    name: str
    quantity: int
    unit: Unit
    reason: str
    by: str
    cost: int


class ThrownAway(Shape):
    item_id: UUID
    quantity: SomeQuantity
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


# ---------- recipes
class Ingredient(Shape):
    # Null for spices and oil, which only have a cost.
    item_id: UUID | None
    name: str
    unit: Unit
    quantity: int
    price: int
    cost: int


class Recipe(Shape):
    dish_id: UUID
    name: str
    price: int
    cost: int
    ingredients: list[Ingredient]


class DishName(Shape):
    id: UUID
    name: str


class RecipeBook(Shape):
    # Those that cost the biggest part of their price first.
    recipes: list[Recipe]
    # What food cost this month, as a part of what these dishes sold for before GST. Null without sales.
    share: float | None
    without: list[DishName]
    # Recipes that Kosh wrote and nobody looked at yet.
    suggested: int
    is_writing: bool
    # Ingredients without a price. Until they have one, nobody knows what the food costs.
    without_price: int


class RecipeItem(Shape):
    id: UUID
    name: str
    unit: Unit
    price: int


class Dearer(Shape):
    name: str
    unit: Unit
    by: int
    on_each_plate: int


class RecipeStart(Shape):
    recipe: Recipe
    is_new: bool
    items: list[RecipeItem]
    # An ingredient whose last delivery cost more than the one before.
    dearer: Dearer | None


class RecipePart(Shape):
    item_id: UUID | None
    quantity: Quantity
    cost: Paise


class RecipeParts(Shape):
    ingredients: Annotated[list[RecipePart], Field(min_length=1, max_length=60)]


# ---------- recipes that Kosh suggests
class SuggestedIngredient(Shape):
    name: str
    unit: Unit
    quantity: int
    # Not in the stock yet.
    is_new: bool


class SuggestedRecipe(Shape):
    dish_id: UUID
    name: str
    price: int
    ingredients: list[SuggestedIngredient]
    note: str


class SuggestedRecipes(Shape):
    recipes: list[SuggestedRecipe]
    is_writing: bool
    # Why the last time did not work.
    problem: str | None
    # Dishes that Kosh has not thought about.
    left: int


class AcceptedIngredient(Shape):
    name: Name
    quantity: SomeQuantity


class AcceptedRecipe(Shape):
    dish_id: UUID
    ingredients: Annotated[list[AcceptedIngredient], Field(min_length=1, max_length=60)]


class AcceptedRecipes(Shape):
    recipes: Annotated[list[AcceptedRecipe], Field(min_length=1, max_length=1000)]


class ItemWithoutPrice(Shape):
    id: UUID
    name: str
    unit: Unit
    quantity: int


class FirstPrice(Shape):
    item_id: UUID
    price: Annotated[Paise, Field(gt=0)]
    quantity: Quantity


class FirstPrices(Shape):
    items: Annotated[list[FirstPrice], Field(min_length=1, max_length=1000)]


# ---------- suppliers
class Supplier(Shape):
    id: UUID
    name: str
    sells: str
    mobile: str
    due: int
    # Of the oldest delivery that is not paid.
    pay_by: date | None
    # Paid so many days after delivery.
    days: int


class SupplierDetails(Shape):
    name: Name
    sells: Line
    mobile: Mobile
    days: Annotated[int, Field(ge=0, le=365)]


class SupplierPayment(Shape):
    amount: Annotated[int, Field(gt=0, le=100_000_000_00)]
    how: Literal["till", "upi", "bank"]
    reference: Reason


# ---------- purchase orders
class PurchaseLine(Shape):
    item_id: UUID
    name: str
    unit: Unit
    quantity: int
    price: int
    received: int | None
    # The price on the supplier's bill.
    billed_price: int | None


class PurchaseReceipt(Shape):
    on: date
    bill_number: str
    payment: Payment
    note: str
    has_photo: bool


class PurchaseOrder(Shape):
    id: UUID
    number: int
    supplier_id: UUID
    supplier: str
    mobile: str
    status: OrderStatus
    sent_at: int | None
    deliver_by: date
    lines: list[PurchaseLine]
    receipt: PurchaseReceipt | None


class PurchaseStart(Shape):
    # Of the next order.
    number: int
    suppliers: list[Supplier]
    stock: list[StockItem]
    # "Tadka House, Koregaon Park"
    from_: Annotated[str, Field(alias="from")]


class PurchaseDraft(Shape):
    supplier_id: UUID
    deliver_by: date
    lines: Annotated[list[ItemQuantity], Field(min_length=1, max_length=200)]
    send: bool


class ReceivedLine(Shape):
    item_id: UUID
    received: Quantity
    billed_price: Paise


class Received(Shape):
    lines: Annotated[list[ReceivedLine], Field(max_length=200)]
    bill_number: Short | Literal[""]
    payment: Payment
    note: Text
    # From the address for photos of bills.
    photo: UUID | None
