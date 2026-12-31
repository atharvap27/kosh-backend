"""Recipes that Kosh writes by itself after a menu was read, and that the owner checks before anything comes out of stock."""

import pytest

from kosh.ai import stand_in
from kosh.assistant import cooking
from tests.conftest import problem
from tests.test_menu_import import IMPORT, add, checked, named, photo
from tests.test_stock import KG, Store

PAGE = "/office/suggested-recipes"


@pytest.fixture
async def office(place):
    return place.restaurant.office


@pytest.fixture
def cook(monkeypatch):
    """What Gemini writes next, by the name of the dish. Returns what it was asked."""
    asked = []

    def say(*answers):
        def answer(data, _):
            recipes = answers[min(len(asked), len(answers) - 1)]
            asked.append(data)
            keys = {dish["name"]: key for key, dish in data["dishes"].items()}
            return {
                "recipes": [
                    {"dish": keys[name], "note": note, "parts": [dict(zip(("name", "unit", "amount", "kind"), part, strict=True)) for part in parts]}
                    for name, (parts, note) in recipes.items()
                    if name in keys
                ]
            }  # fmt: skip

        monkeypatch.setitem(stand_in.ANSWERS, "stock.recipes", answer)
        return asked

    return say


def amounts(page):
    return {
        recipe["name"]: {part["name"]: part["quantity"] for part in recipe["ingredients"]} for recipe in page["recipes"]
    }


async def accept(office, page, *names):
    await office.do(
        "POST", f"{PAGE}/accept",
        {"recipes": [
            {"dishId": recipe["dishId"], "ingredients": [{"name": part["name"], "quantity": part["quantity"]} for part in recipe["ingredients"]]}
            for recipe in page["recipes"] if recipe["name"] in names
        ]},
    )  # fmt: skip


async def test_the_stock_works_from_the_first_bill(place, office, cook):
    """Kosh writes, the owner says yes and what things cost, and the next bill takes them out."""
    cook({"Dal": ([("Toor dal", "kg", 60, "Dry goods"), ("Eggs", "pieces", 0.5, "Other")], "With or without egg?")})
    assert (await office.get(PAGE))["left"] > 1
    await office.do("POST", PAGE)
    page = await office.get(PAGE)
    assert amounts(page) == {}, "Dal is veg, so an egg cannot be in it"
    assert (page["left"], page["isWriting"], page["problem"]) == (0, False, None)


async def test_an_accepted_recipe_makes_items(place, office, cook):
    store = await Store(place).fill()
    asked = cook(
        {"Dal": ([("rice", "kg", 60, "Dry goods"), ("Butter", "kg", 10, "Dairy")], ""), "Naan": ([("Flour", "kg", 90, "Dry goods")], "How big?")}
    )  # fmt: skip
    await office.do("POST", PAGE)
    assert {"name": "Rice", "unit": "kg"} in asked[0]["in the stock already"]
    page = await office.get(PAGE)
    assert amounts(page) == {"Dal": {"Rice": 60, "Butter": 10}, "Naan": {"Flour": 90}}
    assert [part["isNew"] for part in page["recipes"][0]["ingredients"]] == [False, True]
    assert (await office.get("/office/recipes"))["suggested"] == 2

    await accept(office, page, "Dal")
    book = await office.get("/office/recipes")
    assert (book["suggested"], book["withoutPrice"], len(book["recipes"])) == (1, 1, 1)
    [butter] = await office.get("/office/stock-prices")
    assert (butter["name"], butter["quantity"]) == ("Butter", 0)
    await office.do("PUT", "/office/stock-prices", {"items": [{"itemId": butter["id"], "price": 50000, "quantity": KG}]})  # fmt: skip
    assert await office.get("/office/stock-prices") == []
    [recipe] = (await office.get("/office/recipes"))["recipes"]
    assert recipe["cost"] == 600 + 500, "60 g of rice at 100 rupees, and 10 g of butter at 500 rupees a kilo"
    assert await store.left(butter["id"]) == KG

    # The same answer again does nothing.
    await problem(await office.ask("POST", f"{PAGE}/accept", {"recipes": [{"dishId": store.dal, "ingredients": [{"name": "Rice", "quantity": 60}]}]}))  # fmt: skip


async def test_the_owner_changes_or_refuses(place, office, cook):
    store = await Store(place).fill()
    cook({"Dal": ([("Rice", "kg", 60, "Dry goods"), ("Butter", "kg", 10, "Dairy")], ""), "Naan": ([("Flour", "kg", 90, "Dry goods")], "")})  # fmt: skip
    await office.do("POST", PAGE)
    await office.do("DELETE", f"{PAGE}/{store.naan}")
    changed = {"dishId": store.dal, "ingredients": [{"name": "Rice", "quantity": 80}]}
    wrong = {"dishId": store.dal, "ingredients": [{"name": "Gold", "quantity": 1}]}
    await problem(await office.ask("POST", f"{PAGE}/accept", {"recipes": [wrong]}))
    await office.do("POST", f"{PAGE}/accept", {"recipes": [changed]})
    page = await office.get(PAGE)
    assert (page["recipes"], page["left"]) == ([], 0), "Kosh does not come back with what the owner refused"
    [recipe] = (await office.get("/office/recipes"))["recipes"]
    assert [(part["name"], part["quantity"]) for part in recipe["ingredients"]] == [("Rice", 80)]
    await problem(await office.ask("POST", PAGE))


async def test_mistakes_are_asked_about_once_more(place, office, cook):
    await Store(place).fill()
    good = {"Dal": ([("Toor dal", "kg", 60, "Dry goods")], "")}
    asked = cook({"Dal": ([("Rice", "litre", 60, "Dry goods"), ("Chicken", "kg", 9000, "Meat")], "")}, good)
    await office.do("POST", PAGE)
    wrong = asked[1]["mistakes in your last answer"]
    [of_dal] = [wrong[key] for key, dish in asked[1]["dishes"].items() if dish["name"] == "Dal"]
    assert of_dal == ["Rice is counted in kg", "Chicken cannot be the amount for one plate", "Chicken is not veg"]
    assert amounts(await office.get(PAGE)) == {"Dal": {"Toor dal": 60}}


async def test_a_long_menu_goes_in_steps(place, office, cook, monkeypatch):
    monkeypatch.setattr(cooking, "AT_ONCE", 1)
    asked = cook({"Dal": ([("Toor dal", "kg", 60, "Dry goods")], ""), "Naan": ([("Flour", "kg", 90, "Dry goods")], "")})  # fmt: skip
    await office.do("POST", PAGE)
    assert {"Dal", "Naan"} <= amounts(await office.get(PAGE)).keys()
    assert all(len(data["dishes"]) == 1 for data in asked)


async def test_kosh_writes_after_a_menu_was_saved(place, office, cook):
    asked = cook({"Paneer Tikka": ([("Paneer", "kg", 150, "Dairy")], "")})
    await add(office, "menu.jpg", photo())
    dish = named((await office.get(IMPORT))["dishes"], "Paneer Tikka")
    await office.do("POST", f"{IMPORT}/save", {"dishes": [checked(dish)], "goesOn": True})
    assert asked == [], "the owner is still busy with the menu"
    await office.do("POST", f"{IMPORT}/save", {"dishes": [], "goesOn": False})
    assert amounts(await office.get(PAGE)) == {"Paneer Tikka": {"Paneer": 150}}
