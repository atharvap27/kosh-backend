"""The store of the sample restaurant. What was used comes from its past bills, so every report fits the sales.

How much there is today is known from the sample. From there it goes back day by day: what was used is put back, and a
delivery is taken out whenever there would have been too much.
"""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any, NamedTuple
from uuid import UUID, uuid7
from zoneinfo import ZoneInfo

from kosh import stock
from kosh.billing.figures import SOLD
from kosh.core.context import Context
from kosh.counter import Here, here
from kosh.demo.history import insert_many, plan_as_usual, plan_for_many
from kosh.demo.ids import demo_id
from kosh.stock.forecast import FRESH

# Counted once a week. So much of what was used is missing then. Paneer needs a look.
MISSING = {"paneer": 0.11}
USUALLY_MISSING = 0.02
TIMES = {"opening": time(8), "delivery": time(9, 10), "count": time(10), "waste": time(11, 30), "use": time(23)}
FEW_DAYS, WEEK = 3, 7


class Event(NamedTuple):
    day: date
    kind: str
    quantity: int
    reason: str = ""
    person: UUID | None = None
    source: UUID | None = None


async def load_store(context: Context, data: dict[str, Any]) -> None:
    """Once. A restaurant that has a store of its own already keeps it."""
    tx, store = context.tx, data["store"]
    if await tx.value("select 1 from stock.items limit 1"):
        return
    same = {"restaurant_id": context.restaurant_id}
    await insert_many(tx, "stock.suppliers", [
        {**same, "id": demo_id("supplier", each["id"]), "name": each["name"], "sells": each["sells"], "mobile": each["mobile"], "pays_after": each["days"], "created_at": "2026-01-01"}
        for each in store["suppliers"]
    ])  # fmt: skip
    await insert_many(tx, "stock.items", [
        {**same, "id": demo_id("item", each["id"]), "name": each["name"], "unit": each["unit"], "kind": each["kind"]} for each in store["items"]
    ])  # fmt: skip
    # The owner may have removed a dish, or started with other ones.
    dishes = {row.id for row in await tx.all("select id from menu.dishes")}
    recipes = {demo_id("dish", int(code)): parts for code, parts in store["recipes"].items()}
    await insert_many(tx, "stock.recipes", [
        {**same, "dish_id": dish, "created_at": "2026-01-01"} for dish in recipes if dish in dishes
    ])  # fmt: skip
    await insert_many(tx, "stock.recipe_lines", [
        {**same, "dish_id": dish, "position": position, "item_id": item and demo_id("item", item), "quantity": quantity, "cost": cost}
        for dish, parts in recipes.items() if dish in dishes
        for position, (item, quantity, cost) in enumerate(parts, 1)
    ])  # fmt: skip
    for outlet, levels in store["outlets"].items():
        own = replace(context, outlet=demo_id("outlet", outlet))
        await _Outlet(own, await here(own), store, levels, is_main=outlet == data["outlets"][0]["id"]).load()


class _Outlet:
    def __init__(
        self, context: Context, place: Here, store: dict[str, Any], levels: dict[str, list[int]], *, is_main: bool
    ) -> None:
        self.context, self.tx, self.place, self.store, self.levels = context, context.tx, place, store, levels
        self.is_main = is_main
        self.today = place.day
        self.same = {"restaurant_id": context.restaurant_id, "outlet_id": context.outlet_id}
        self.entries: list[dict[str, object]] = []

    async def load(self) -> None:
        used, spices = await self._used()
        first = min([*(day for days in used.values() for day in days), self.today])
        orders = self.store["orders"] if self.is_main else []
        received: dict[tuple[int, str], int] = {}
        for item in self.store["items"]:
            quantity, _ = self.levels[item["id"]]
            past = self._past(item, used.get(demo_id("item", item["id"]), {}), first, orders)
            for event in past:
                if event.source:
                    received[event.source.int, item["id"]] = event.quantity
            left = 0
            for event in past:
                left += event.quantity
                self._add(event, demo_id("item", item["id"]), left, stock.worth(item["price"], event.quantity))
            if left != quantity:
                raise RuntimeError(f"{item['name']} does not add up")
        for day, cost in spices.items():
            self._add(Event(day, "use", 0), None, 0, cost)
        await insert_many(self.tx, "stock.outlet_items", [
            {**self.same, "item_id": demo_id("item", each["id"]), "place": each["place"], "supplier_id": demo_id("supplier", each["supplier"]),
             "price": each["price"], "price_before": each["priceBefore"], "quantity": self.levels[each["id"]][0]}
            for each in self.store["items"]
        ])  # fmt: skip
        if orders:
            await self._buy(orders, received)
        await insert_many(self.tx, "stock.entries", self.entries)

    async def _used(self) -> tuple[dict[UUID, dict[date, int]], dict[date, int]]:
        """By item and day, and what spices cost on each day."""
        await plan_for_many(self.tx)
        rows = await self.tx.all(
            "select b.business_day as day, r.item_id, sum(l.quantity / 1000 * r.quantity)::bigint as quantity, sum(l.quantity / 1000 * r.cost)::bigint as cost"  # noqa: S608
            " from billing.bills b join billing.bill_lines l on l.bill_id = b.id join stock.recipe_lines r on r.dish_id = l.dish_id"
            f" where b.outlet_id = :outlet and b.state in {SOLD} and b.business_day < :today group by 1, 2",
            outlet=self.context.outlet_id, today=self.today,
        )  # fmt: skip
        await plan_as_usual(self.tx)
        used = defaultdict[UUID, dict[date, int]](dict)
        for row in rows:
            if row.item_id:
                used[row.item_id][row.day] = row.quantity
        return used, {row.day: row.cost for row in rows if row.item_id is None and row.cost}

    def _past(self, item: dict[str, Any], used: dict[date, int], first: date, orders: list[Any]) -> list[Event]:
        """What happened to one item, the oldest first."""
        left, usual = self.levels[item["id"]]
        supplier = next(each["name"] for each in self.store["suppliers"] if each["id"] == item["supplier"])
        wasted = [each for each in self.store["wastage"] if self.is_main and each["item"] == item["id"]]
        ordered = {
            self.today - timedelta(days=order["receivedAgo"]): (demo_id("purchase", order["number"]), came)
            for order in orders if order["receivedAgo"] is not None
            for name, _, came in order["lines"] if name == item["id"]
        }  # fmt: skip
        cook = demo_id("person", "ramesh" if self.is_main else "ganesh")
        # Not everything comes on the same day.
        every = FEW_DAYS if item["kind"] in FRESH else WEEK
        turn = sum(item["id"].encode()) % every
        events: list[Event] = []

        def goes(event: Event) -> None:
            nonlocal left
            events.append(event)
            left -= event.quantity

        for day in _back(self.today, first):
            if day in used:
                goes(Event(day, "use", -used[day]))
            for each in wasted:
                if day == self.today - timedelta(days=each["ago"]):
                    goes(Event(day, "waste", -each["quantity"], each["reason"], demo_id("person", each["by"])))
            if day.weekday() == 0 and day != self.today and used:
                week = sum(used.get(day - timedelta(days=ago), 0) for ago in range(1, 8))
                missing = round(week * MISSING.get(item["id"], USUALLY_MISSING) / 100) * 100
                if missing:
                    goes(Event(day, "count", -missing, "Not known", cook))
            if day in ordered:
                source, came = ordered[day]
                if came := min(came, left // 500 * 500):
                    goes(Event(day, "delivery", came, supplier, cook, source))
            elif used and day != self.today and day.toordinal() % every == turn and left >= usual:
                goes(Event(day, "delivery", left // usual * usual, supplier, cook))
        if left:
            goes(Event(first, "opening", left))
        return events[::-1]

    def _at(self, event: Event) -> datetime:
        return min(datetime.combine(event.day, TIMES[event.kind], ZoneInfo(self.place.zone)), self.place.at)

    def _add(self, event: Event, item: UUID | None, left: int, cost: int) -> None:
        self.entries.append({
            **self.same, "id": uuid7(), "item_id": item, "kind": event.kind, "quantity": event.quantity, "left_after": left, "cost": cost,
            "reason": event.reason, "source_id": event.source, "business_day": event.day, "person_id": event.person, "at": self._at(event),
        })  # fmt: skip

    async def _buy(self, orders: list[Any], received: dict[tuple[int, str], int]) -> None:
        """The last purchase orders, and what is owed for them."""
        prices = {each["id"]: each["price"] for each in self.store["items"]}
        rows, lines, dues = [], [], []
        owed = defaultdict[str, int](int)
        for order in orders:
            order_id, came_on = demo_id("purchase", order["number"]), None
            if order["receivedAgo"] is not None:
                came_on = self.today - timedelta(days=order["receivedAgo"])
            total = 0
            for position, (item, quantity, came) in enumerate(order["lines"], 1):
                if came is not None:
                    # Never more than there was room for. What was short stays short.
                    short, came = quantity - came, received.get((order_id.int, item), 0)
                    quantity = came + short
                if quantity == 0:
                    continue
                total += stock.worth(prices[item], came or 0)
                lines.append({
                    "restaurant_id": self.context.restaurant_id, "order_id": order_id, "position": position, "item_id": demo_id("item", item),
                    "quantity": quantity, "price": prices[item], "received": came, "billed_price": None if came is None else prices[item],
                })  # fmt: skip
            sent = self._at(Event(self.today - timedelta(days=order["sentAgo"]), "opening", 0))
            rows.append({
                **self.same, "id": order_id, "number": order["number"], "supplier_id": demo_id("supplier", order["supplier"]),
                "status": "received" if came_on else "sent", "deliver_by": self.today + timedelta(days=order["deliverIn"]), "created_at": sent, "sent_at": sent,
                "received_at": came_on and self._at(Event(came_on, "delivery", 0)), "received_on": came_on, "bill_number": order["billNumber"],
                "paid_how": came_on and "later", "note": "",
            })  # fmt: skip
            if came_on and total:
                supplier = next(each for each in self.store["suppliers"] if each["id"] == order["supplier"])
                owed[supplier["id"]] += total
                pay_by = came_on + timedelta(days=supplier["days"])
                dues.append(self._due(supplier["id"], "delivery", total, came_on, order=order_id, pay_by=pay_by))
        for supplier in self.store["suppliers"]:
            # What is left from before, or what was paid already, so that the sample's sum is right.
            rest, day = supplier["due"] - owed[supplier["id"]], self.today - timedelta(days=1)
            if rest > 0:
                pay_by = self.today + timedelta(days=supplier["payIn"])
                dues.append(self._due(supplier["id"], "delivery", rest, day, pay_by=pay_by))
            elif rest < 0:
                dues.append(self._due(supplier["id"], "payment", -rest, day, paid_how="upi"))
        await insert_many(self.tx, "stock.purchase_orders", rows)
        await insert_many(self.tx, "stock.purchase_order_lines", lines)
        await insert_many(self.tx, "stock.supplier_entries", dues)

    def _due(
        self, supplier: str, kind: str, amount: int, day: date, *, order: UUID | None = None, pay_by: date | None = None, paid_how: str | None = None
    ) -> dict[str, object]:  # fmt: skip
        return {
            **self.same, "id": uuid7(), "supplier_id": demo_id("supplier", supplier), "kind": kind, "amount": amount, "order_id": order,
            "pay_by": pay_by, "paid_how": paid_how, "reference": "", "business_day": day, "at": self._at(Event(day, "delivery", 0)),
        }  # fmt: skip


def _back(today: date, first: date) -> Iterator[date]:
    for ago in range((today - first).days + 1):
        yield today - timedelta(days=ago)
