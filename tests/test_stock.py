"""The store: what bills take out, counting, wastage, recipes, suppliers, purchase orders and the forecast."""

import io
import json
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from openpyxl import Workbook

from kosh.core.context import Context
from kosh.counter import ingredients
from kosh.demo import load
from kosh.demo.store import _Outlet
from kosh.stock.forecast import Kitchen, Use, runs_out, urgency, usual_order
from tests.conftest import problem
from tests.test_menu import JPEG
from tests.test_walls import _restaurant_id

KG = 1000
PHOTO = {"Idempotency-Key": "", "Content-Type": "application/octet-stream"}


def new_id():
    return str(uuid.uuid4())


class Store:
    """Rice, paneer and spices for the Dal, and a supplier who brings them."""

    def __init__(self, place):
        self.place, self.office = place, place.restaurant.office

    async def fill(self):
        self.supplier, self.rice, self.paneer = new_id(), new_id(), new_id()
        details = {"name": "Mandi Fresh", "sells": "Vegetables", "mobile": "9822000101", "days": 7}
        await self.office.do("PUT", f"/office/suppliers/{self.supplier}", details)
        await self.add(self.rice, "Rice", 10 * KG, 10000)
        await self.add(self.paneer, "Paneer", 2 * KG, 32000)
        dishes = {dish["name"]: dish["id"] for dish in (await self.office.get("/setup"))["dishes"]}
        self.dal, self.naan = dishes["Dal"], dishes["Naan"]
        return self

    async def add(self, item, name, quantity, price, **more):
        new = {"id": item, "name": name, "unit": "kg", "kind": "Dairy", "place": "Cold room", "quantity": quantity, "price": price, "supplierId": self.supplier}  # fmt: skip
        await self.office.do("POST", "/office/stock", {"items": [new | more]})

    async def cook(self):
        """One Dal takes 200 g of rice, 50 g of paneer and spices for 5 rupees: 20 + 16 + 5 rupees."""
        parts = [
            {"itemId": self.rice, "quantity": 200, "cost": 0},
            {"itemId": self.paneer, "quantity": 50, "cost": 0},
            {"itemId": None, "quantity": 0, "cost": 500},
        ]
        await self.office.do("PUT", f"/office/recipes/{self.dal}", {"ingredients": parts})

    async def left(self, item=None):
        return next(
            row["quantity"] for row in await self.office.get("/office/stock") if row["id"] == (item or self.rice)
        )

    async def moves(self, item=None):
        return (await self.office.get(f"/office/stock/{item or self.rice}"))["moves"]

    async def order(self, quantity=5 * KG, send=True, order=None):
        order = order or new_id()
        lines = [{"itemId": self.rice, "quantity": quantity}]
        await self.office.do("PUT", f"/office/purchase-orders/{order}", {"supplierId": self.supplier, "deliverBy": "2027-01-05", "lines": lines, "send": send})  # fmt: skip
        return order

    async def receive(self, order, received=5 * KG, price=10000, payment="later", photo=None):
        lines = [{"itemId": self.rice, "received": received, "billedPrice": price}]
        body = {"lines": lines, "billNumber": "MF-1", "payment": payment, "note": "", "photo": photo}
        return await self.office.ask("POST", f"/office/purchase-orders/{order}/receive", body)


@pytest.fixture
async def store(place):
    return await Store(place).fill()


# ---------- what bills use
async def test_a_paid_bill_takes_its_food_out_once(place, store, database):
    await store.cook()
    bill = await place.start("Dal", "Dal", "Naan")
    assert await store.left() == 10 * KG, "nothing leaves before the bill is paid"
    await place.pay(bill, 47300)
    assert (await store.left(), await store.left(store.paneer)) == (9600, 1900)
    assert (await store.office.get("/office/stock"))[0]["isLearning"], "two weeks of bills are needed"
    [line, opening] = await store.moves()
    assert (line["kind"], line["change"], line["left"], line["dishes"]) == ("use", -400, 9600, 1)
    assert (opening["kind"], opening["change"]) == ("opening", 10 * KG)
    # The job may run a second time.
    async with database.transaction(await _restaurant_id(database, place.restaurant)) as tx:
        again = await tx.one("select id, details from core.jobs where name = 'stock.use'")
        restaurant = await tx.value("select restaurant_id from core.jobs where id = :id", id=again.id)
    await ingredients._use(database, restaurant, again.details)
    assert await store.left() == 9600


async def test_a_cancelled_dish_counts_only_if_it_was_cooked(place, store):
    await store.cook()
    bill = await place.seat("T1", "Dal", "Naan")
    await place.phone.do("POST", f"/bills/{bill['id']}/kots", {})
    [line] = [each for each in (await place.till.get(f"/bills/{bill['id']}"))["lines"] if each["name"] == "Dal"]
    path = f"/bills/{bill['id']}/lines/{line['id']}/cancel"
    yes = await place.agree("cancel-dish", bill["id"], 20000)
    answer = await place.till.ask("POST", path, {"quantity": 1, "reason": "Late", "wasted": True}, **yes)
    assert answer.is_success, answer.text
    assert await store.left() == 9800
    assert (await store.moves())[0]["kind"] == "cancelled"


async def test_a_sale_never_waits_for_the_count(place, store):
    """More is used than Kosh knew. The screen shows zero, and the next delivery starts from there."""
    await store.cook()
    await store.office.do("POST", f"/office/stock/{store.rice}/adjust", {"thereIs": 100, "reason": "Spilled"})
    await place.pay(await place.start("Dal"), 21000)
    assert await store.left() == 0
    order = await store.order()
    assert (await store.receive(order)).is_success
    assert await store.left() == 5 * KG
    assert [move["kind"] for move in await store.moves()][:2] == ["delivery", "below-zero"]


async def test_nothing_is_saved_without_recipes(place, store, database):
    await place.pay(await place.start("Dal"), 21000)
    async with database.transaction(await _restaurant_id(database, place.restaurant)) as tx:
        assert await tx.value("select count(*) from core.jobs where name = 'stock.use'") == 0


# ---------- counting and wastage
async def test_counting(store):
    office = store.office
    await office.do("PUT", f"/office/stock-count/lines/{store.rice}", {"counted": 9 * KG, "reason": "Spilled"})
    await office.do("PUT", f"/office/stock-count/lines/{store.paneer}", {"counted": 2 * KG, "reason": ""})
    typed = {line["item"]["name"]: line["counted"] for line in await office.get("/office/stock-count")}
    assert typed == {"Rice": 9 * KG, "Paneer": 2 * KG}
    assert await office.do("POST", "/office/stock-count/finish") == 1
    assert await store.left() == 9 * KG
    assert {line["counted"] for line in await office.get("/office/stock-count")} == {None}
    assert (await store.moves())[0]["reason"] == "Spilled"
    # It is written down that someone looked, also where nothing was missing.
    assert (await store.moves(store.paneer))[0]["kind"] == "count"


async def test_wastage(store):
    wasted = {"itemId": store.paneer, "quantity": 500, "reason": "Spoiled"}
    await store.office.do("POST", "/office/wastage", wasted)
    [line] = await store.office.get("/office/wastage")
    assert (line["name"], line["quantity"], line["cost"], line["reason"], line["by"]) == ("Paneer", 500, 16000, "Spoiled", "Asha Rao")  # fmt: skip
    await problem(await store.office.ask("POST", "/office/wastage", wasted | {"quantity": 2 * KG}))
    assert await store.left(store.paneer) == 1500
    [seen, *_] = (await store.office.get("/office/activity"))["lines"]
    assert seen["what"] == "Threw away 0.5 kg Paneer, ₹160. Spoiled"


async def test_items_have_one_name(store):
    new = {"id": new_id(), "name": "RICE", "unit": "kg", "kind": "Dairy", "place": "Bar", "quantity": 0, "price": 1, "supplierId": None}  # fmt: skip
    answer = await store.office.ask("POST", "/office/stock", {"items": [new]})
    assert (await problem(answer))["detail"] == "Rice is in your stock already."


async def test_an_item_is_the_same_in_another_outlet(store):
    office = store.office
    first = (await office.get("/office/outlets"))["current"]["id"]
    other = new_id()
    await office.do("POST", "/office/outlets", {"id": other, "name": "Baner"})
    await office.do("PUT", "/office/outlets/chosen", {"id": other})
    assert await office.get("/office/stock") == []
    await store.add(new_id(), "rice", 3 * KG, 12000)
    [row] = await office.get("/office/stock")
    assert (row["id"], row["name"], row["quantity"], row["price"]) == (store.rice, "Rice", 3 * KG, 12000)
    new = {"id": new_id(), "name": "Paneer", "unit": "litre", "kind": "Dairy", "place": "Bar", "quantity": 0, "price": 1, "supplierId": None}  # fmt: skip
    await problem(await office.ask("POST", "/office/stock", {"items": [new]}))
    await office.do("PUT", "/office/outlets/chosen", {"id": first})
    assert await store.left() == 10 * KG


async def test_a_sheet_is_read_but_not_saved(store):
    book = Workbook()
    book.active.append(["Item", "Quantity"])
    book.active.append(["=1+1", 6.5])
    content = io.BytesIO()
    book.save(content)
    headers = PHOTO | {"Idempotency-Key": new_id()}
    answer = await store.office.http.post("/office/stock/sheet", content=content.getvalue(), headers=headers)
    assert answer.json() == [["Item", "Quantity"], ["", "6.5"]]
    assert len(await store.office.get("/office/stock")) == 2


# ---------- recipes and what food costs
async def test_recipes_and_food_cost(place, store):
    office = store.office
    book = await office.get("/office/recipes")
    assert (book["recipes"], book["share"], len(book["without"])) == ([], None, 3)
    await store.cook()
    # 200 rupees before GST, with food for 41 rupees. The Naan has no recipe, so it does not count.
    await place.pay(await place.start("Dal", "Naan"), 26300)
    book = await office.get("/office/recipes")
    [recipe] = book["recipes"]
    assert (recipe["name"], recipe["cost"], recipe["price"], book["share"]) == ("Dal", 4100, 20000, 0.205)
    # Thrown away food costs money too.
    await office.do("POST", "/office/wastage", {"itemId": store.rice, "quantity": 1000, "reason": "Expired"})
    assert (await office.get("/office/recipes"))["share"] == 0.705

    await store.receive(await store.order(), price=12000)
    start = await office.get(f"/office/recipes/{store.dal}")
    assert start["dearer"] == {"name": "Rice", "unit": "kg", "by": 2000, "onEachPlate": 400}
    assert start["recipe"]["cost"] == 4500 and not start["isNew"]
    strange = {"ingredients": [{"itemId": new_id(), "quantity": 1, "cost": 0}]}
    assert (await office.ask("PUT", f"/office/recipes/{store.dal}", strange)).status_code == 404
    here = f"from={date.today()}&to={date.today()}"
    [rice] = [row for row in await office.get(f"/office/reports/stock?{here}") if row["name"] == "Rice"]
    assert (rice["planned"], rice["actual"], rice["worth"]) == (200, 1200, 10000)
    [day] = await office.get(f"/office/reports/food-cost?{here}")
    assert (day["sales"], day["covered"], day["cost"]) == (25000, 20000, 14100)
    shares = {row["name"]: row["foodCost"] for row in await office.get(f"/office/reports/items?{here}")}
    assert shares == {"Dal": 0.225, "Naan": None}
    assert (await office.get(f"/office/reports/outlets?{here}"))[0]["foodCost"] == 0.705
    await office.do("DELETE", f"/office/recipes/{store.dal}")
    assert (await office.get(f"/office/recipes/{store.dal}"))["isNew"]


# ---------- buying
async def test_an_order_from_draft_to_dues(store, database):
    office = store.office
    order = await store.order(4 * KG, send=False)
    assert (await office.get("/office/purchase-orders/start"))["number"] == 2
    await store.order(5 * KG, send=True, order=order)
    [row] = await office.get("/office/purchase-orders")
    assert (row["number"], row["status"], row["lines"][0]["quantity"]) == (1, "sent", 5 * KG)
    assert next(item["coming"] for item in await office.get("/office/stock") if item["name"] == "Rice") == 5 * KG
    changed = {"supplierId": store.supplier, "deliverBy": "2027-01-05", "lines": [{"itemId": store.rice, "quantity": 1}], "send": True}  # fmt: skip
    await problem(await office.ask("PUT", f"/office/purchase-orders/{order}", changed))
    async with database.transaction(await _restaurant_id(database, store.place.restaurant)) as tx:
        message = await tx.one("select mobile, text, state from messaging.messages where kind = 'purchase-order'")
    assert (message.mobile, message.state) == ("9822000101", "only written down")
    assert "PO 1\nRice: 5 kg\nPlease deliver on Tuesday, 5 January by 9 am." in message.text

    assert (await store.receive(order, 4 * KG, 11000)).is_success
    await problem(await store.receive(order))
    assert await store.left() == 14 * KG
    detail = await office.get(f"/office/stock/{store.rice}")
    assert (detail["item"]["price"], detail["item"]["priceBefore"]) == (11000, 10000)
    assert detail["moves"][0]["reason"] == "Mandi Fresh"
    receipt = (await office.get(f"/office/purchase-orders/{order}"))["receipt"]
    assert (receipt["billNumber"], receipt["payment"], receipt["hasPhoto"]) == ("MF-1", "later", False)
    [supplier] = await office.get("/office/suppliers")
    assert supplier["due"] == 44000 and supplier["payBy"] == str(date.fromisoformat(receipt["on"]) + timedelta(days=7))


async def test_cancelled_orders(store):
    draft, sent = await store.order(send=False), await store.order()
    for order in (draft, sent):
        await store.office.do("POST", f"/office/purchase-orders/{order}/cancel")
    [row] = await store.office.get("/office/purchase-orders")
    assert (row["id"], row["status"]) == (sent, "cancelled")
    await problem(await store.receive(sent))
    assert await store.left() == 10 * KG


async def test_paying_suppliers(place, store):
    office = store.office
    await store.receive(await store.order(), payment="upi")
    assert (await office.get("/office/suppliers"))[0]["due"] == 0
    await store.receive(await store.order())
    pay = {"amount": 20000, "how": "till", "reference": "Raju"}
    path = f"/office/suppliers/{store.supplier}/payments"
    before = (await place.till.ask("GET", "/day")).json()
    await office.do("POST", path, pay)
    [supplier] = await office.get("/office/suppliers")
    assert supplier["due"] == 30000
    # The till must have less cash now, or the day would close with money missing.
    await problem(await office.ask("POST", path, pay | {"amount": 40000}))
    await office.do("POST", path, {"amount": 30000, "how": "bank", "reference": ""})
    [supplier] = await office.get("/office/suppliers")
    assert (supplier["due"], supplier["payBy"]) == (0, None)
    assert before is not None
    lines = [line["what"] for line in (await office.get("/office/activity"))["lines"]]
    assert "₹200 to Mandi Fresh marked paid, with cash from the till" in lines


async def test_cash_for_a_supplier_leaves_the_drawer(place, store):
    await store.receive(await store.order())
    manager = await place.agree("close-day")
    await place.till.ask("POST", "/day/permission", {}, **manager)
    path = f"/office/suppliers/{store.supplier}/payments"
    # There are 2,000 rupees in the drawer, and 500 are owed.
    await store.office.do("POST", path, {"amount": 50000, "how": "till", "reference": ""})
    await store.receive(await store.order(30 * KG), 30 * KG)
    refusal = await store.office.ask("POST", path, {"amount": 200000, "how": "till", "reference": ""})
    assert (await problem(refusal))["detail"] == "There is not that much cash in the drawer."
    assert (await store.office.get("/office/suppliers"))[0]["due"] == 300000


async def test_the_photo_of_a_bill_is_not_public(store, browser):
    headers = PHOTO | {"Idempotency-Key": new_id()}
    answer = await store.office.http.post("/office/purchase-orders/photos", content=JPEG, headers=headers)
    saved = answer.json()["id"]
    order = await store.order()
    assert (await store.receive(order, photo=saved)).is_success
    assert (await store.office.ask("GET", f"/office/purchase-orders/{order}/photo")).content == JPEG
    assert (await browser("guest").ask("GET", f"/files/{saved}")).status_code == 404


async def test_only_with_the_right(place, store, phones):
    """Kavita is a manager and may. Without the tick the pages are shut."""
    office, r = store.office, place.restaurant
    mobile = f"9{uuid.uuid4().int % 10**9:09d}"
    await office.do("PUT", f"/people/{place.manager}", {"name": "Kavita Joshi", "role": "Manager", "mobile": mobile, "pin": None})  # fmt: skip
    await office.do("PUT", f"/people/{place.manager}/office-access", {"allowed": True})
    kavita = r.browser("office")
    await kavita.do("POST", "/office/codes", {"mobile": mobile})
    await kavita.do("POST", "/office/session", {"code": phones.codes[mobile]})
    assert len(await kavita.get("/office/stock")) == 2
    roles = await office.get("/office/roles")
    line = next(each for each in roles["permissions"] if each["name"] == "Manage stock and buying")
    line["allowed"] = [False] * len(line["allowed"])
    await office.do("PUT", "/office/roles", roles)
    for path in ("stock", "recipes", "suppliers", "purchase-orders", "wastage", "stock-count"):
        assert (await kavita.ask("GET", f"/office/{path}")).status_code == 403


# ---------- the forecast
def kitchen(hour=12, today=date(2026, 12, 28)):  # A Monday.
    zone = ZoneInfo("Asia/Kolkata")
    hours = [0.0] * 24
    hours[13], hours[20] = 0.5, 0.5
    return Kitchen(datetime.combine(today, time(hour), zone), today, "Asia/Kolkata", time(3), hours)


def test_when_something_runs_out():
    every_day = Use((1000.0,) * 7, is_known=True)
    here = kitchen()
    at = runs_out(1200, every_day, here)
    assert at == datetime(2026, 12, 29, 13, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert urgency(at, here) == "bad"
    assert urgency(runs_out(2000 + 700, every_day, here), here) == "warn"
    assert urgency(runs_out(3000 + 100, every_day, here), here) == "good"
    # After lunch only the dinner is left of today.
    assert runs_out(600, every_day, kitchen(16)).day == 29
    busy_weekend = Use((100.0,) * 5 + (3000.0, 3000.0), is_known=True)
    assert runs_out(1500, busy_weekend, here).weekday() == 5
    assert runs_out(0, every_day, here) == here.now.replace(hour=13)


def test_nothing_is_said_before_there_is_enough_to_go_by():
    assert runs_out(100, Use((1000.0,) * 7), kitchen()) is None
    assert runs_out(100, Use(is_known=True), kitchen()) is None
    assert runs_out(10**8, Use((1.0,) * 7, is_known=True), kitchen()) is None
    assert urgency(None, kitchen()) == "good"


def test_the_usual_order():
    assert usual_order(Use(), "Dairy", 6000) == 6000
    assert usual_order(Use((1000.0,) * 7), "Dairy", None) == 3000
    assert usual_order(Use((1100.0,) * 7), "Dry goods", None) == 8000
    assert usual_order(Use(), "Dairy", None) == 1000


async def test_the_forecast_from_past_days(place, store, database):
    """Three weeks of 500 g a day, and more on Saturdays."""
    await store.cook()
    restaurant = await _restaurant_id(database, place.restaurant)
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant)
        outlet = await tx.value("select id from restaurants.outlets")
        today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        for ago in range(1, 22):
            day = today - timedelta(days=ago)
            await tx.run(
                "insert into stock.entries (id, restaurant_id, outlet_id, item_id, kind, quantity, business_day, at)"
                " values (:id, :restaurant, :outlet, :item, 'use', :quantity, :day, now())",
                id=uuid.uuid4(), restaurant=context.restaurant_id, outlet=outlet, item=store.rice,
                quantity=-1400 if day.weekday() == 5 else -500, day=day,
            )  # fmt: skip
    # The hours of the day come from bills. This one is from today, so there is nothing to go by yet.
    row = next(each for each in await store.office.get("/office/stock") if each["id"] == store.rice)
    assert row["usedEachDay"] == round((6 * 500 + 1400) / 7) and row["runsOutAt"] is None and not row["isLearning"]
    assert row["usualOrder"] == 2000


# ---------- the sample restaurant
def test_the_past_of_the_sample_adds_up():
    data = json.loads((Path(load.__file__).parent / "tadka.json").read_text(encoding="utf-8"))["store"]
    today = date(2026, 12, 28)
    context, here = SimpleNamespace(tx=None, restaurant_id=None, outlet_id=None), SimpleNamespace(day=today)
    levels = data["outlets"]["main"]
    outlet = _Outlet(context, here, data, levels, is_main=True)
    for item in data["items"]:
        used = {today - timedelta(days=ago): levels[item["id"]][1] // 3 + ago for ago in range(1, 90)}
        left, days = 0, []
        for event in outlet._past(item, used, today - timedelta(days=90), data["orders"]):
            left += event.quantity
            days.append(event.day)
            assert left >= 0, f"{item['name']} on {event.day}"
        assert left == levels[item["id"]][0]
        assert days == sorted(days)
