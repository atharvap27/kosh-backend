"""What Ask Kosh may prepare: new prices of one dish, or a purchase order. Nothing happens before the owner approves, and the
owner can take it back.
"""

import json
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any, Literal
from uuid import UUID, uuid7
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import Row

from kosh import restaurants, stock
from kosh.ai import talks
from kosh.assistant.periods import day_text
from kosh.assistant.queries import Block, closest, many, outlets_for, table
from kosh.billing import figures
from kosh.billing.figures import Period
from kosh.core.context import Context
from kosh.core.problems import Problem, not_found, refused
from kosh.core.words import amount_of, money
from kosh.counter import here, store
from kosh.menu import editing
from kosh.stock import buying

# Above these, the owner is asked a second time.
BIG_ORDER = 2_500_000
BIG_CUT = 30
MONTH = 30


class PriceWish(BaseModel):
    dish: str = Field(description="The name from the list of dishes")
    outlet: str = Field(description="The name of an outlet, or all")
    how: Literal["to", "more", "less", "percent-more", "percent-less"]
    amount: float = Field(description="Rupees, or percent for percent-more and percent-less")


class WishedItem(BaseModel):
    item: str = Field(description="The name from the list of stock items")
    quantity: float = Field(description="As the owner said, in the unit of the item. 0 if they did not say")


class OrderWish(BaseModel):
    outlet: str = Field(description="The name of an outlet. Empty for the one that is open now")
    supplier: str = Field(description="The name from the list of suppliers, or empty")
    items: list[WishedItem] = Field(description="Empty if the owner wants whatever runs out soon")


@dataclass(frozen=True)
class Prepared:
    kind: Literal["price", "order"]
    change: dict[str, Any]
    facts: dict[str, object]
    plain: str


class NotPossible(Exception):
    """A sentence that says why nothing was prepared."""


# ---------- preparing
def _new_price(wish: PriceWish, now: int) -> int:
    amount = round(wish.amount * 100)
    new = {
        "to": amount, "more": now + amount, "less": now - amount,
        "percent-more": round(now * (1 + wish.amount / 100)), "percent-less": round(now * (1 - wish.amount / 100)),
    }[wish.how]  # fmt: skip
    # Whole rupees, unless someone asked for a price with paise.
    return new if wish.how == "to" else (new + 50) // 100 * 100


async def prepare_price(context: Context, wish: PriceWish) -> Prepared:
    menu = {dish.name: (dish_id, dish) for dish_id, dish, _ in await editing.every_dish(context, context.outlet_id)}
    name = closest(wish.dish, list(menu))
    if name is None:
        raise NotPossible(f"I did not find “{wish.dish}” on your menu.")
    dish_id, dish = menu[name]
    every = await restaurants.outlets(context)
    wanted = outlets_for(wish.outlet or "all", every, context.outlet_id)
    priced = dish.sizes[0] if dish.sizes else dish
    prices: list[dict[str, Any]] = []
    for outlet, own in every:
        now = priced.other_prices.get(outlet, priced.price)
        prices.append({"outlet": str(outlet), "name": own, "now": now, "new": _new_price(wish, now) if outlet in wanted else now})  # fmt: skip
    if any(not 0 < price["new"] <= 10_000_000 for price in prices):
        raise NotPossible(f"That is not a possible price for {name}.")
    if all(price["new"] == price["now"] for price in prices):
        raise NotPossible(f"{name} has that price already.")
    place = await here(context)
    month = Period([outlet for outlet, _ in every], place.opening_day - timedelta(days=MONTH), place.opening_day - timedelta(days=1))  # fmt: skip
    sold = {row.name: row.quantity for row in await figures.dishes(context, month)}.get(name, 0)
    change = {"dish": str(dish_id), "name": name, "size": dish.sizes[0].name if dish.sizes else "", "prices": prices, "sold": sold}  # fmt: skip
    lines = [f"{price['name']}: {money(price['now'])} now, {money(price['new'])} new" for price in prices]
    facts: dict[str, object] = {"prepared, not done yet": f"a new price for {name}", "prices": lines, "starts": "on the next bill, after the owner approves"}  # fmt: skip
    return Prepared("price", change, facts, "I can do that. Please check the change first.")


async def prepare_order(context: Context, wish: OrderWish) -> Prepared:
    every = await restaurants.outlets(context)
    outlet = next(iter(outlets_for(wish.outlet, every, context.outlet_id)))
    context = replace(context, outlet=outlet)
    items = await stock.levels(context, await store.kitchen(context))
    if wish.items:
        names = {item.name: item for item in items}
        chosen = []
        for each in wish.items:
            name = closest(each.item, list(names))
            if name is None:
                raise NotPossible(f"I did not find “{each.item}” in your stock.")
            item = names[name]
            chosen.append((item, round(each.quantity * 1000) or item.suggested or item.usual_order))
    else:
        chosen = [(item, item.suggested) for item in items if item.suggested]
    if not chosen:
        raise NotPossible("Nothing has to be ordered now. Everything lasts for the next days.")
    suppliers = list(dict.fromkeys(item.supplier for item, _ in chosen if item.supplier_id))
    if not suppliers:
        raise NotPossible(f"{chosen[0][0].name} has no supplier yet. Choose one on its page in Stock first.")
    supplier = (closest(wish.supplier, suppliers) if wish.supplier else None) or suppliers[0]
    own = [(item, quantity) for item, quantity in chosen if item.supplier == supplier]
    deliver_by = (await here(context)).calendar_day + timedelta(days=1)
    change = {
        "outlet": str(outlet), "supplier": str(own[0][0].supplier_id), "name": supplier, "deliverBy": deliver_by.isoformat(),
        "lines": [{"item": str(item.id), "name": item.name, "unit": item.unit, "quantity": quantity, "price": item.price} for item, quantity in own],
    }  # fmt: skip
    others = [f"{item.name} from {item.supplier or 'no supplier'}" for item, _ in chosen if item.supplier != supplier]
    facts: dict[str, object] = {
        "prepared, not done yet": f"a purchase order for {supplier}", "outlet": dict(every)[outlet], "delivery": day_text(deliver_by),
        "items": [f"{item.name}: {amount_of(quantity, item.unit)}" for item, quantity in own], "in total": money(_amount(change)),
        "also needed, but not in this order": others or "nothing",
    }  # fmt: skip
    more = f" You also need {', '.join(others)}." if others else ""
    return Prepared("order", change, facts, f"This is an order for **{supplier}**. Please check it first.{more}")


def _amount(change: dict[str, Any]) -> int:
    return sum(stock.worth(line["price"], line["quantity"]) for line in change["lines"])


# ---------- showing
def shown(kind: str, change: dict[str, Any]) -> dict[str, object]:
    """The panel under the answer: a title, a table, a remark, and what the edit window needs."""
    if kind == "price":
        prices = change["prices"]
        rows: list[list[object]] = [[price["name"], money(price["now"]), {"text": money(price["new"]), "strong": True}] for price in prices]  # fmt: skip
        detail = "Starts on the next bill. Open bills keep the old price."
        if change["size"]:
            detail += f" Only {change['size']} changes, the other sizes stay."
        if change["sold"]:
            detail += f" You sold {change['sold']:,} in the last {MONTH} days."
        return {
            "title": f"Change the price of {change['name']}", "table": table(["Outlet", ">Now", ">New"], rows), "detail": detail,
            "change": {"kind": "price", "dishId": change["dish"], "prices": [price["new"] for price in prices]},
        }  # fmt: skip
    lines = change["lines"]
    order: Block = table(
        ["Item", ">Order", ">Amount"], [[line["name"], amount_of(line["quantity"], line["unit"]), money(stock.worth(line["price"], line["quantity"]))] for line in lines],
        sum=["Total", "", money(_amount(change))],
    )  # fmt: skip
    return {
        "title": f"Order from {change['name']}?", "table": order, "detail": f"For delivery on {day_text(date.fromisoformat(change['deliverBy']))}, at the last prices you paid.",
        "change": {"kind": "order", "outlet": change["outlet"], "supplierId": change["supplier"], "lines": [{"itemId": line["item"], "quantity": line["quantity"] / 1000} for line in lines]},
    }  # fmt: skip


# ---------- deciding
async def _lock(context: Context, turn: UUID, *states: str) -> Row[Any]:
    row = await talks.lock_action(context, turn)
    if row is None:
        raise not_found("This change")
    if row.state not in states:
        raise refused("This was decided already. Load the page again.")
    return row


async def edit(context: Context, turn: UUID, values: list[float]) -> None:
    """New prices in paise by outlet, or quantities by item. An item with 0 is left out."""
    row = await _lock(context, turn, "prepared")
    change = row.change
    parts = change["prices" if row.kind == "price" else "lines"]
    if len(values) != len(parts):
        raise refused("This change is different now. Load the page again.")
    if row.kind == "price":
        if any(not 0 < value <= 10_000_000 for value in values):
            raise refused("Type a price above 0.")
        change["prices"] = [price | {"new": round(value)} for price, value in zip(parts, values, strict=True)]
    else:
        if any(not 0 <= value <= 1_000_000 for value in values) or not any(values):
            raise refused("Type at least one quantity.")
        change["lines"] = [line | {"quantity": round(value * 1000)} for line, value in zip(parts, values, strict=True) if round(value * 1000)]  # fmt: skip
    await talks.change_action(context, turn, json.dumps(change))
    context.changed("conversations")


def _check_twice(kind: str, change: dict[str, Any], sure: bool) -> None:
    if sure:
        return
    why = ""
    if kind == "order" and _amount(change) > BIG_ORDER:
        why = f"This order is for {money(_amount(change))}."
    if kind == "price" and any(price["new"] * 100 < price["now"] * (100 - BIG_CUT) for price in change["prices"]):
        why = f"This price is more than {BIG_CUT}% lower than now."
    if why:
        raise Problem(409, "ask-again", f"{why} Press Approve again if that is right.")


async def approve(context: Context, turn: UUID, *, sure: bool) -> None:
    row = await _lock(context, turn, "prepared")
    change = row.change
    _check_twice(row.kind, change, sure)
    place = await here(context)
    at = place.at.astimezone(ZoneInfo(place.zone))
    start = f"**Approved by you at {at.hour % 12 or 12}:{at:%M} {'am' if at.hour < 12 else 'pm'}.**"
    before: dict[str, Any]
    if row.kind == "price":
        await _set_prices(context, change, "now", "new")
        before = {}
        prices = change["prices"]
        same = len({price["new"] for price in prices}) == 1
        lines = " and ".join(f"{price['name']} {money(price['new'])}" for price in prices)
        text = f"The price is now {money(prices[0]['new'])}." if same else f"The prices are now {lines}."
    else:
        order = uuid7()
        own = replace(context, outlet=UUID(change["outlet"]))
        wanted = {UUID(line["item"]): line["quantity"] for line in change["lines"]}
        await store.save_order(own, order, UUID(change["supplier"]), date.fromisoformat(change["deliverBy"]), wanted, send=True)  # fmt: skip
        [saved] = await buying.orders(own, order)
        before = {"order": str(order)}
        text = (
            f"PO {saved.row.number} with {many(len(wanted), 'item')} for {money(_amount(change))} is saved. Kosh is not connected to WhatsApp yet,"
            f" so call {change['name']} or write to them yourself."
        )
    await talks.decide_action(context, turn, "approved", f"{start} {text}", json.dumps(before))
    context.changed("conversations", "menu", "stock")


async def _set_prices(context: Context, change: dict[str, Any], from_: str, to: str) -> None:
    dish_id = UUID(change["dish"])
    dish = next((dish for own, dish, _ in await editing.every_dish(context, context.outlet_id) if own == dish_id), None)
    if dish is None:
        raise not_found(change["name"])
    priced = dish.sizes[0] if dish.sizes else dish
    changed = [price for price in change["prices"] if price["now"] != price["new"]]
    if any(priced.other_prices.get(UUID(price["outlet"]), priced.price) != price[from_] for price in changed):
        raise refused(f"Someone changed the price of {change['name']} since then. Ask Kosh again.")
    await editing.save_prices(context, [editing.Price(dish_id, UUID(price["outlet"]), price[to]) for price in changed], {})  # fmt: skip
    context.changed("menu", "setup")


async def cancel(context: Context, turn: UUID) -> None:
    await _lock(context, turn, "prepared")
    await talks.decide_action(context, turn, "cancelled", "Cancelled. Nothing was changed.", "{}")
    context.changed("conversations")


async def undo(context: Context, turn: UUID) -> None:
    """Puts everything back as it was before the approval. It can then be approved again."""
    row = await _lock(context, turn, "approved")
    if row.kind == "price":
        await _set_prices(context, row.change, "new", "now")
    else:
        await buying.cancel(replace(context, outlet=UUID(row.change["outlet"])), UUID(row.before["order"]))
    await talks.reopen_action(context, turn)
    context.changed("conversations", "stock")
