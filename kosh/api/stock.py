"""The store in the Back office: stock, counting, wastage, recipes, suppliers and purchase orders."""

import asyncio
from datetime import timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Body, Request, Response
from sqlalchemy import Row

from kosh import ai, stock
from kosh.api import stock_shapes as shape
from kosh.api.access import office_right
from kosh.api.menu_shapes import SavedFile
from kosh.api.routing import changes, entered, reads
from kosh.assistant import cooking
from kosh.core import audit, files, sheets
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.core.redis import limit
from kosh.core.times import milliseconds
from kosh.counter import here, store
from kosh.stock import NewItem, buying, recipes, suggested, suppliers

router = APIRouter()
may_manage = office_right("stock.manage")
CHART_DAYS = 7
MOVES = 60
RECIPES_A_DAY = 5


# ---------- what is in the store
def _item(item: stock.Item) -> shape.StockItem:
    return shape.StockItem.model_validate(vars(item) | {"runs_out_at": milliseconds(item.runs_out_at)})


@router.get("/office/stock")
@reads(may_manage)
async def get_stock(context: Context) -> list[shape.StockItem]:
    """What runs out first is at the top."""
    return [_item(item) for item in await stock.levels(context, await store.kitchen(context))]


@router.get("/office/stock/{item}")
@reads(may_manage)
async def get_stock_item(context: Context, item: UUID) -> shape.StockDetail | None:
    kitchen = await store.kitchen(context)
    found = next((each for each in await stock.levels(context, kitchen) if each.id == item), None)
    if found is None:
        return None
    first = kitchen.today - timedelta(days=CHART_DAYS - 1)
    used = await stock.used_by_day(context, item, first, kitchen.today)
    days = [first + timedelta(days=ahead) for ahead in range(CHART_DAYS)]
    return shape.StockDetail(
        item=_item(found),
        days=[shape.DayUse(day=day, used=used.get(day, 0)) for day in days],
        moves=[
            shape.StockMove(
                at=milliseconds(row.at), kind=row.kind, reason=row.reason, dishes=row.dishes, change=row.quantity,
                left=max(0, row.left_after), by=row.by,
            )
            for row in await stock.history(context, item, MOVES)
        ],
    )  # fmt: skip


@router.post("/office/stock", status_code=204)
@changes(may_manage)
async def add_stock_items(context: Context, body: shape.NewStockItems) -> None:
    items = [
        NewItem(each.id, each.name, each.unit, each.kind, each.place, each.quantity, each.price, each.supplier_id)
        for each in body.items
    ]
    await stock.add(context, items, (await here(context)).day)
    context.changed("stock")


@router.post("/office/stock/sheet")
@changes(may_manage)
async def read_stock_sheet(
    _: Context, body: Annotated[bytes, Body(media_type="application/octet-stream")]
) -> list[list[str]]:
    """The cells of an Excel or CSV file. The app shows what it found in them before anything is added."""
    return await asyncio.to_thread(sheets.read, body, "items")


@router.post("/office/stock/{item}/adjust", status_code=204)
@changes(may_manage)
async def adjust_stock(context: Context, item: UUID, body: shape.StockAdjustment) -> None:
    await store.adjust(context, item, body.there_is, body.reason)


# ---------- counting
@router.get("/office/stock-count")
@reads(may_manage)
async def get_stock_count(context: Context) -> list[shape.CountLine]:
    typed = await stock.count_so_far(context)
    return [
        shape.CountLine(
            item=_item(item),
            counted=typed[item.id].counted if item.id in typed else None,
            reason=typed[item.id].reason if item.id in typed else "",
        )
        for item in await stock.levels(context, await store.kitchen(context))
    ]


@router.put("/office/stock-count/lines/{item}", status_code=204)
@changes(may_manage)
async def save_count_line(context: Context, item: UUID, body: shape.CountedLine) -> None:
    await stock.save_count_line(context, item, body.counted, body.reason)
    context.changed("stock")


@router.post("/office/stock-count/finish")
@changes(may_manage)
async def finish_count(context: Context) -> int:
    """Returns how many items changed."""
    return await store.finish_count(context)


# ---------- thrown away
@router.get("/office/wastage")
@reads(may_manage)
async def get_wastage(context: Context) -> list[shape.Wastage]:
    """Of the last seven days, the newest first."""
    since = (await here(context)).day - timedelta(days=6)
    return [
        shape.Wastage(
            id=row.id, at=milliseconds(row.at), name=row.name, quantity=row.quantity, unit=row.unit, reason=row.reason,
            by=row.by, cost=row.cost,
        )
        for row in await stock.wasted(context, since)
    ]  # fmt: skip


@router.post("/office/wastage", status_code=204)
@changes(may_manage)
async def add_wastage(context: Context, body: shape.ThrownAway) -> None:
    await store.throw_away(context, body.item_id, body.quantity, body.reason)


# ---------- recipes
def _recipe(recipe: store.Recipe) -> shape.Recipe:
    return shape.Recipe(
        dish_id=recipe.dish, name=recipe.name, price=recipe.price, cost=recipe.cost,
        ingredients=[
            shape.Ingredient(
                item_id=part.item_id, name=part.name or "Spices and oil", unit=part.unit, quantity=part.quantity, price=part.price,
                cost=recipes.cost_of([part]),
            )
            for part in recipe.parts
        ],
    )  # fmt: skip


@router.get("/office/recipes")
@reads(may_manage)
async def get_recipes(context: Context) -> shape.RecipeBook:
    book = await store.recipe_book(context)
    today = (await here(context)).day
    costs = await store.food_cost(context, [context.outlet_id], today.replace(day=1), today)
    written = {recipe.dish for recipe in book}
    run = await suggested.last_run(context)
    return shape.RecipeBook(
        recipes=[_recipe(recipe) for recipe in sorted(book, key=lambda each: -each.cost / max(1, each.price))],
        share=store.share(costs, context.outlet_id),
        without=[shape.DishName(id=dish, name=name) for dish, (name, _) in (await store.dishes(context)).items() if dish not in written],
        suggested=len(await _suggested(context)), is_writing=bool(run and run.is_running),
        without_price=len(await recipes.without_price(context, context.outlet_id)),
    )  # fmt: skip


@router.get("/office/recipes/{dish}")
@reads(may_manage)
async def get_recipe(context: Context, dish: UUID) -> shape.RecipeStart | None:
    known = (await store.dishes(context)).get(dish)
    if known is None:
        return None
    parts = (await recipes.lines(context, dish)).get(dish, [])
    dearer = max(parts, key=lambda part: stock.worth(max(0, part.dearer), part.quantity), default=None)
    return shape.RecipeStart(
        recipe=_recipe(store.Recipe(dish, *known, parts)),
        is_new=not parts,
        items=[shape.RecipeItem(**row._asdict()) for row in await recipes.items(context)],
        dearer=shape.Dearer(name=dearer.name, unit=dearer.unit, by=dearer.dearer, on_each_plate=stock.worth(dearer.dearer, dearer.quantity))
        if dearer and dearer.dearer > 0 else None,
    )  # fmt: skip


@router.put("/office/recipes/{dish}", status_code=204)
@changes(may_manage)
async def save_recipe(context: Context, dish: UUID, body: shape.RecipeParts) -> None:
    if dish not in await store.dishes(context):
        raise not_found("This dish")
    await recipes.save(context, dish, [recipes.Part(part.item_id, part.quantity, part.cost) for part in body.ingredients])  # fmt: skip
    context.changed("stock")


@router.delete("/office/recipes/{dish}", status_code=204)
@changes(may_manage)
async def remove_recipe(context: Context, dish: UUID) -> None:
    await recipes.remove(context, dish)
    context.changed("stock")


# ---------- recipes that Kosh suggests
async def _suggested(context: Context) -> list[shape.SuggestedRecipe]:
    """Those with ingredients, in menu order."""
    waiting = await suggested.waiting(context)
    there = {item.name.lower() for item in await recipes.items(context)}
    return [
        shape.SuggestedRecipe(
            dish_id=dish, name=name, price=price, note=waiting[dish].note,
            ingredients=[
                shape.SuggestedIngredient(name=part.name, unit=part.unit, quantity=part.quantity, is_new=part.name.lower() not in there)
                for part in waiting[dish].parts
            ],
        )
        for dish, (name, price) in (await store.dishes(context)).items()
        if dish in waiting and waiting[dish].parts
    ]  # fmt: skip


@router.get("/office/suggested-recipes")
@reads(may_manage)
async def get_suggested_recipes(context: Context) -> shape.SuggestedRecipes:
    run = await suggested.last_run(context)
    return shape.SuggestedRecipes(
        recipes=await _suggested(context),
        is_writing=bool(run and run.is_running),
        problem=run.problem if run else None,
        left=len(await cooking.without_recipe(context)),
    )


@router.post("/office/suggested-recipes", status_code=204)
@changes(may_manage)
async def suggest_recipes(context: Context) -> None:
    """Kosh does it by itself after a menu was read. This is for later."""
    ai.check_connected()
    await limit(f"recipes:{context.restaurant_id}", RECIPES_A_DAY, 86_400, "Kosh wrote recipes many times today. Try again tomorrow.")  # fmt: skip
    if not await cooking.ask(context):
        raise refused("Kosh is writing already, or has thought about every dish.")


@router.post("/office/suggested-recipes/accept", status_code=204)
@changes(may_manage)
async def accept_recipes(context: Context, body: shape.AcceptedRecipes) -> None:
    await suggested.accept(
        context, {recipe.dish_id: {part.name: part.quantity for part in recipe.ingredients} for recipe in body.recipes}
    )
    await audit.note(context, "recipes.accepted", after={"recipes": len(body.recipes)})
    context.changed("stock")


@router.delete("/office/suggested-recipes/{dish}", status_code=204)
@changes(may_manage)
async def refuse_recipe(context: Context, dish: UUID) -> None:
    await suggested.refuse(context, dish)
    context.changed("stock")


@router.get("/office/stock-prices")
@reads(may_manage)
async def get_items_without_price(context: Context) -> list[shape.ItemWithoutPrice]:
    return [shape.ItemWithoutPrice(**row._asdict()) for row in await recipes.without_price(context, context.outlet_id)]


@router.put("/office/stock-prices", status_code=204)
@changes(may_manage)
async def save_first_prices(context: Context, body: shape.FirstPrices) -> None:
    items = {each.item_id: (each.price, each.quantity) for each in body.items}
    await stock.set_first_prices(context, items, (await here(context)).day)
    context.changed("stock")


# ---------- suppliers
def _supplier(row: Row[Any]) -> shape.Supplier:
    return shape.Supplier(
        id=row.id,
        name=row.name,
        sells=row.sells,
        mobile=row.mobile,
        due=row.due,
        pay_by=row.pay_by,
        days=row.pays_after,
    )


@router.get("/office/suppliers")
@reads(may_manage)
async def get_suppliers(context: Context) -> list[shape.Supplier]:
    """Who has to be paid first is at the top."""
    return [_supplier(row) for row in await suppliers.everyone(context)]


@router.put("/office/suppliers/{supplier}", status_code=204)
@changes(may_manage)
async def save_supplier(context: Context, supplier: UUID, body: shape.SupplierDetails) -> None:
    await suppliers.save(context, suppliers.Supplier(supplier, body.name, body.sells, body.mobile, body.days))
    context.changed("stock")


@router.post("/office/suppliers/{supplier}/payments", status_code=204)
@changes(may_manage)
async def pay_supplier(context: Context, supplier: UUID, body: shape.SupplierPayment) -> None:
    """Only written down. Kosh does not move the money."""
    await store.pay_supplier(context, supplier, body.amount, body.how, body.reference)


# ---------- purchase orders
def _order(order: buying.Order) -> shape.PurchaseOrder:
    row = order.row
    return shape.PurchaseOrder(
        id=row.id, number=row.number, supplier_id=row.supplier_id, supplier=row.supplier, mobile=row.mobile, status=row.status,
        sent_at=milliseconds(row.sent_at), deliver_by=row.deliver_by,
        lines=[
            shape.PurchaseLine(
                item_id=line.item_id, name=line.name, unit=line.unit, quantity=line.quantity, price=line.price,
                received=line.received, billed_price=line.billed_price,
            )
            for line in order.lines
        ],
        receipt=shape.PurchaseReceipt(
            on=row.received_on, bill_number=row.bill_number, payment=row.paid_how, note=row.note, has_photo=row.photo_id is not None,
        )
        if row.received_on else None,
    )  # fmt: skip


@router.get("/office/purchase-orders")
@reads(may_manage)
async def get_purchase_orders(context: Context) -> list[shape.PurchaseOrder]:
    return [_order(order) for order in await buying.orders(context)]


@router.get("/office/purchase-orders/start")
@reads(may_manage)
async def start_purchase_order(context: Context) -> shape.PurchaseStart:
    details = (await here(context)).details
    return shape.PurchaseStart(
        number=await buying.next_number(context),
        suppliers=[_supplier(row) for row in await suppliers.everyone(context)],
        stock=[_item(item) for item in await stock.levels(context, await store.kitchen(context))],
        from_=f"{details.name}, {details.outlet}",
    )


@router.post("/office/purchase-orders/cover")
@reads(may_manage)
async def get_cover(
    context: Context, body: Annotated[list[shape.ItemQuantity], Body(max_length=200)]
) -> list[shape.RunOut]:
    """When these items would run out if so much more of each arrived. Changes nothing."""
    arriving = {line.item_id: line.quantity for line in body}
    ends = await stock.lasts_until(context, await store.kitchen(context), arriving)
    return [shape.RunOut(item_id=item, at=milliseconds(at)) for item, at in ends.items()]


@router.post("/office/purchase-orders/photos")
@changes(may_manage)
async def add_bill_photo(
    context: Context, body: Annotated[bytes, Body(media_type="application/octet-stream")]
) -> SavedFile:
    """A photo of a supplier's bill. The order keeps the ID once it is received."""
    return SavedFile(id=await files.add(context, "supplier-bill", body))


@router.get("/office/purchase-orders/{order}")
@reads(may_manage)
async def get_purchase_order(context: Context, order: UUID) -> shape.PurchaseOrder | None:
    return next((_order(each) for each in await buying.orders(context, order)), None)


@router.put("/office/purchase-orders/{order}", status_code=204)
@changes(may_manage)
async def save_purchase_order(context: Context, order: UUID, body: shape.PurchaseDraft) -> None:
    wanted = {line.item_id: line.quantity for line in body.lines}
    await store.save_order(context, order, body.supplier_id, body.deliver_by, wanted, send=body.send)


@router.post("/office/purchase-orders/{order}/cancel", status_code=204)
@changes(may_manage)
async def cancel_purchase_order(context: Context, order: UUID) -> None:
    await buying.cancel(context, order)
    context.changed("stock")


@router.post("/office/purchase-orders/{order}/receive", status_code=204)
@changes(may_manage)
async def receive_purchase_order(context: Context, order: UUID, body: shape.Received) -> None:
    came = {line.item_id: (line.received, line.billed_price) for line in body.lines}
    receipt = buying.Receipt(came, body.bill_number, body.payment, body.note, body.photo)
    await store.receive(context, order, receipt)


@router.get("/office/purchase-orders/{order}/photo", response_class=Response)
async def get_bill_photo(request: Request, order: UUID) -> Response:
    async with entered(request, may_manage) as context:
        photo = await buying.photo_of(context, order)
    content = await files.read(photo.id) if photo else None
    if photo is None or content is None:
        raise not_found("This photo")
    return Response(content, media_type=photo.content_type)
