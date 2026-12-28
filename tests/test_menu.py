"""Changing the menu in the Back office: dishes, categories, add-ons, prices for each outlet, and photos."""

import io
import uuid

import httpx
from PIL import Image

from kosh.core import files
from tests.conftest import problem


def jpeg(width=900, height=600):
    made = io.BytesIO()
    Image.new("RGB", (width, height), "orange").save(made, "JPEG")
    return made.getvalue()


JPEG = jpeg()
DISH = {
    "code": 201, "letters": "PTM", "name": "Paneer Tikka Masala", "hindi": "पनीर टिक्का मसाला", "description": "Smoky paneer", "descriptionHindi": "धुएँ वाला पनीर",
    "category": "Food", "station": "Tandoor", "gst": "5%", "hsn": "", "food": "veg", "price": 32000, "otherPrices": {}, "notAt": [], "sizes": [],
    "addOns": [], "soldOn": ["dine-in", "takeaway", "table-qr", "website"], "hours": None, "photo": None, "popular": False,
}  # fmt: skip


async def add(office, **change):
    dish = str(uuid.uuid4())
    await office.do("PUT", f"/office/dishes/{dish}", DISH | change)
    return dish


async def named(browser, path, name):
    found = await browser.get(path)
    return next(
        (each for each in (found["dishes"] if isinstance(found, dict) else found) if each["name"] == name), None
    )


async def test_a_dish_goes_to_every_app_and_back(place):
    office = place.restaurant.office
    dish = await add(office)
    saved = await named(office, "/office/menu", DISH["name"])
    assert saved == DISH | {"id": dish, "inStock": True}
    sold = await named(place.till, "/menu", DISH["name"])
    assert (sold["price"], sold["code"], sold["letters"], sold["station"]) == (32000, 201, "PTM", "Tandoor")

    # A new description needs a new translation.
    await office.do("PUT", f"/office/dishes/{dish}", DISH | {"description": "New", "code": 202, "hsn": "2106"})
    changed = await named(office, "/office/menu", DISH["name"])
    assert (changed["code"], changed["descriptionHindi"], changed["hsn"]) == (202, "", "2106")

    for wrong, says in (
        ({"code": 202}, "Code 202 belongs to Paneer Tikka Masala"),
        ({"code": 300}, "a dish called Paneer Tikka Masala"),
        ({"code": 300, "name": "Pav"}, "The letters PTM belong to"),
    ):
        answer = await office.ask("PUT", f"/office/dishes/{uuid.uuid4()}", DISH | wrong)
        assert says in (await problem(answer))["detail"]

    await office.do("PUT", f"/office/dishes/{dish}/stock", {"inStock": False})
    assert (await named(place.till, "/menu", DISH["name"]))["outSince"]
    assert (await named(office, "/office/menu", DISH["name"]))["inStock"] is False
    await office.do("PUT", f"/office/dishes/{dish}/stock", {"inStock": True})
    assert (await named(place.till, "/menu", DISH["name"]))["outSince"] is None

    await office.do("DELETE", f"/office/dishes/{dish}")
    assert await named(place.till, "/menu", DISH["name"]) is None
    answer = await office.ask("PUT", f"/office/dishes/{dish}", DISH)
    await problem(answer, "not-found")
    said = [line["what"] for line in (await office.get("/office/activity?group=prices"))["lines"]]
    assert said[:2] == [f"Removed the dish {DISH['name']}", f"New dish: {DISH['name']}"]


async def test_prices_differ_by_outlet_and_size(place):
    office = place.restaurant.office
    baner = str(uuid.uuid4())
    await office.do("POST", "/office/outlets", {"id": baner, "name": "Baner"})
    first = (await office.get("/office/outlets"))["all"][0]["id"]
    sizes = [
        {"name": "Half", "hindi": "हाफ", "price": 18000, "otherPrices": {baner: 17000}},
        {"name": "Full", "hindi": "", "price": 32000, "otherPrices": {}},
    ]
    dish = await add(office, sizes=sizes)
    sold = await named(place.till, "/menu", DISH["name"])
    assert [(size["name"], size["price"]) for size in sold["sizes"]] == [("Half", 18000), ("Full", 32000)]

    # The table of prices is about the first size.
    changes = {
        "prices": [{"dish": dish, "outlet": first, "price": 19000}, {"dish": dish, "outlet": baner, "price": 17500}]
    }
    await office.do("PUT", "/office/prices", changes | {"notAt": {}})
    saved = await named(office, "/office/menu", DISH["name"])
    assert (saved["price"], saved["otherPrices"]) == (19000, {baner: 17500})
    assert (saved["sizes"][0]["price"], saved["sizes"][0]["otherPrices"], saved["sizes"][1]["price"]) == (
        19000,
        {baner: 17500},
        32000,
    )
    said = [line["what"] for line in (await office.get("/office/activity?group=prices"))["lines"]]
    assert set(said[:2]) == {
        f"Price of {DISH['name']} Half at {(await office.get('/office/outlets'))['all'][0]['name']}, ₹180, now ₹190",
        f"Price of {DISH['name']} Half at Baner, ₹170, now ₹175",
    }

    dal = (await named(office, "/office/menu", "Dal"))["id"]
    await office.do(
        "PUT", "/office/prices", {"prices": [{"dish": dal, "outlet": first, "price": 21000}], "notAt": {dal: [baner]}}
    )
    said = (await office.get("/office/activity?group=prices"))["lines"][0]["what"]
    # Baner has no price of its own, so the new one counts there too.
    assert said == "Price of Dal, ₹200, now ₹210"
    assert (await named(office, "/office/menu", "Dal"))["notAt"] == [baner]
    assert (await named(place.till, "/menu", "Dal"))["price"] == 21000
    stranger = {"prices": [{"dish": dal, "outlet": str(uuid.uuid4()), "price": 1}], "notAt": {}}
    await problem(await office.ask("PUT", "/office/prices", stranger), "not-found")


async def test_a_new_price_leaves_paid_bills_alone(place):
    office = place.restaurant.office
    bill = await place.start("Dal")
    await place.paper(bill)
    paid = await place.pay(bill, 21000)
    dal = await named(office, "/office/menu", "Dal")
    details = {name: value for name, value in dal.items() if name not in ("id", "inStock")}
    await office.do("PUT", f"/office/dishes/{dal['id']}", details | {"price": 25000, "name": "Dal Fry"})
    after = await place.till.get(f"/bills/{bill['id']}")
    assert after["lines"][0]["name"] == "Dal" and after["lines"][0]["unitPrice"] == paid["lines"][0]["unitPrice"]


async def test_categories(place):
    office = place.restaurant.office
    category = {"name": "Drinks", "hindi": "ड्रिंक्स", "gst": "18%", "shown": True}
    await office.do("PUT", "/office/categories", {"before": None, "category": category})
    answer = await office.ask("PUT", "/office/categories", {"before": None, "category": category})
    assert "There is a category called Drinks already" in (await problem(answer))["detail"]
    cola = await add(office, name="Cola", letters="", category="Drinks", gst="40%")

    async def rate():
        return (await named(office, "/office/menu", "Cola"))["gst"]

    # A new name leaves the dish's own rate alone, a new rate does not.
    await office.do("PUT", "/office/categories", {"before": "Drinks", "category": category | {"name": "Cold drinks"}})
    assert await rate() == "40%"
    await office.do(
        "PUT", "/office/categories", {"before": "Cold drinks", "category": category | {"gst": "5%", "shown": False}}
    )
    assert await rate() == "5%"
    # Hidden from guests, not from the counter.
    assert await named(place.till, "/menu", "Cola")

    await office.do("PUT", "/office/categories/place", {"name": "Drinks", "to": 0})
    assert [each["name"] for each in (await office.get("/office/menu"))["categories"]] == ["Drinks", "Food"]
    answer = await office.ask("POST", "/office/categories/removal", {"name": "Drinks"})
    assert "Move its dishes" in (await problem(answer))["detail"]
    await office.do("DELETE", f"/office/dishes/{cola}")
    await office.do("POST", "/office/categories/removal", {"name": "Drinks"})
    assert [each["name"] for each in (await office.get("/office/menu"))["categories"]] == ["Food"]
    # The name is free again.
    await office.do("PUT", "/office/categories", {"before": None, "category": category})


async def test_add_ons(place):
    office = place.restaurant.office
    dal, naan = [(await named(office, "/office/menu", name))["id"] for name in ("Dal", "Naan")]
    butter = str(uuid.uuid4())
    path, details = f"/office/add-ons/{butter}", {"name": "Extra butter", "hindi": "", "price": 2000}
    await office.do("PUT", path, details | {"dishes": [dal, naan]})
    bill = await place.till.do(
        "POST", "/bills",
        {"id": str(uuid.uuid4()), "kind": "takeaway", "first": {"code": place.dishes["Dal"], "addOns": ["Extra butter"], "quantity": 2}},
    )  # fmt: skip
    assert bill["lines"][0]["unitPrice"] == 22000
    await place.till.do("POST", f"/bills/{bill['id']}/kots", {})
    [saved] = (await office.get("/office/menu"))["addOns"]
    assert saved == details | {"id": butter, "usedOn": 2, "sold": 2}
    await office.do("PUT", path, details | {"price": 2500, "dishes": [naan]})
    assert (await named(place.till, "/menu", "Dal"))["addOns"] == []
    assert (await named(place.till, "/menu", "Naan"))["addOns"][0]["price"] == 2500
    await office.do("DELETE", path)
    assert (await office.get("/office/menu"))["addOns"] == []


async def send_photo(office, content):
    headers = {"Idempotency-Key": str(uuid.uuid4()), "Content-Type": "application/octet-stream"}
    return await office.http.post("/office/files", content=content, headers=headers)


async def test_photos(place, browser):
    office = place.restaurant.office
    assert "JPG, PNG and WebP" in (await problem(await send_photo(office, b"<svg onload=alert(1)>")))["detail"]
    await problem(await send_photo(office, b"\xff\xd8\xff" + b"0" * files.MOST_BYTES), "too-large")
    # Only the start of a photo, and a small file with a huge picture in it.
    assert "did not open" in (await problem(await send_photo(office, JPEG[:100])))["detail"]
    await problem(await send_photo(office, jpeg(4000, 3000)), "too-large")
    photo = (await send_photo(office, JPEG)).json()["id"]
    dish = await add(office, photo=photo)
    assert (await named(office, "/office/menu", DISH["name"]))["photo"] == photo

    # An <img> cannot send headers, and guests have no session.
    stranger = httpx.AsyncClient(transport=office.http._transport, base_url="http://kosh.test/api")
    answer = await stranger.get(f"/files/{photo}")
    assert (answer.content, answer.headers["content-type"]) == (JPEG, "image/jpeg")
    assert "immutable" in answer.headers["cache-control"]
    small = await stranger.get(f"/files/{photo}?small=true")
    assert small.headers["content-type"] == "image/webp"
    assert Image.open(io.BytesIO(small.content)).size == (320, 213)

    # The old photo goes away with the change.
    await office.do("PUT", f"/office/dishes/{dish}", DISH)
    assert (await stranger.get(f"/files/{photo}")).status_code == 404
    assert await files.read(uuid.UUID(photo)) is None
    assert await files.read(uuid.UUID(photo), is_small=True) is None


async def test_supabase_storage_gets_the_key_in_its_own_header():
    kept, buckets, asked = {}, set(), []

    def answer(request):
        asked.append(request)
        path = request.url.path.removeprefix("/storage/v1/")
        if path == "bucket":
            buckets.add("kosh")
            return httpx.Response(200, json={"name": "kosh"})
        missing = httpx.Response(400, json={"statusCode": "404", "error": "Not found"})
        name = path.split("/")[-1]
        if request.method == "POST":
            if not buckets:
                return missing
            kept[name] = request.content
            return httpx.Response(200, json={})
        if name not in kept:
            return missing
        return httpx.Response(200, content=kept.pop(name) if request.method == "DELETE" else kept[name])

    storage = files.Supabase("https://abc.supabase.co/", "sb_secret_x", httpx.MockTransport(answer))
    await storage.put("a", JPEG, "image/jpeg")
    assert await storage.get("a") == JPEG
    await storage.remove("a")
    assert await storage.get("a") is None
    await storage.remove("a")
    assert all(
        request.headers["apikey"] == "sb_secret_x" and "authorization" not in request.headers for request in asked
    )


async def test_a_manager_needs_the_right(place, other_restaurant):
    theirs = await add(other_restaurant.office)
    mine = place.restaurant.office
    answer = await mine.ask("PUT", f"/office/dishes/{theirs}", DISH)
    assert answer.status_code == 404
    assert (await other_restaurant.office.get("/office/menu"))["dishes"][0]["name"] == DISH["name"]
