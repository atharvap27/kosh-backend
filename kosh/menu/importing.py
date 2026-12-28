"""Reads a menu from photos, a PDF or a sheet. Gemini reads photos and PDF pages, one after the other; our own code reads sheets.

Nothing gets onto the menu until someone has checked it. What Kosh could not read well needs a look, and an unclear price
stays empty: it is never guessed. GST is never read from a menu.
"""

import asyncio
import io
import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from statistics import median
from typing import Any, Literal
from uuid import UUID, uuid7

from pydantic import BaseModel, Field
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError
from sqlalchemy import Row

from kosh import ai, kitchen
from kosh.ai.gemini import File
from kosh.core import audit, sheets
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.files import picture_type
from kosh.core.jobs import job
from kosh.core.problems import Problem, not_found, refused
from kosh.menu import add_dish, editing

MOST_PAGES = 20
MOST_BYTES = 5_000_000
MOST_DISHES = 600
MOST_PRICE = 10_000_000
# After this many tries, the page counts as not read, and the next one starts.
MOST_TRIES = 3
NO_CATEGORY = "Menu"
# A price this many times higher or lower than usual in its category is often a wrongly read one.
FAR_OFF = 8
type Food = Literal["veg", "non-veg", "egg"]


@dataclass
class ReadDish:
    name: str
    category: str
    food: Food
    # Null if it is not clear. A dish with sizes has the price of the first one.
    price: int | None
    sizes: list[tuple[str, int]] = field(default_factory=list)
    # Why it needs a look.
    check: str | None = None
    id: str = field(default_factory=lambda: str(uuid7()))


# ---------- what Gemini answers
class Size(BaseModel):
    name: str = Field(description="Such as Half, Full, Small, Large, Veg or Chicken, as printed")
    price: str = Field(description="As printed, or empty if you cannot read it for certain")


class Line(BaseModel):
    name: str = Field(description="As printed, in its own script and spelling, without a number or a veg symbol")
    heading: str = Field(description="The heading of its part of the menu as printed, or empty")
    price: str = Field(description="As printed. Empty if there are sizes, or if you cannot read it for certain")
    sizes: list[Size] = Field(description="Only if the dish has more than one price")
    food: Literal["veg", "non-veg", "egg", "unknown"]
    food_is_marked: bool = Field(description="Whether the menu itself says so, with a symbol, a word or a heading")
    name_is_clear: bool = Field(description="False if part of the name is hidden, blurred or cut off")


class Page(BaseModel):
    readable: bool = Field(description="False if the picture is too blurred or dark to read, or shows no menu")
    dishes: list[Line]


READ_PAGE = ai.Task(
    name="menu.page",
    instructions="""You read menus of restaurants in India. You get one page as a picture or as a PDF.
Return every dish and drink on it, from top to bottom, column by column.
- Copy names as they are printed. Do not translate them and do not correct the spelling.
- Copy each price as it is printed, such as 180 or 1,250. If a digit is hidden, blurred or in doubt, leave the price empty. \
Never guess a price, and never take one from another dish.
- Photos are often tilted or curved. Follow the slope of the letters and of the dotted line from each name to its own price. \
The first name of a column belongs to the first price, and the last name to the last price.
- A dish with more than one price, such as Half and Full, is one dish with sizes.
- One price for a choice, such as "Naan: plain or butter 60", is one dish.
- Leave out headings, notes, opening hours, offers, taxes and service charge.
- Other numbers next to a dish, such as calories, weight, pieces or a code, are not prices.
- food: use the mark on the menu if there is one. Otherwise judge from the name: meat, fish and seafood are non-veg, egg \
without meat is egg, everything else is veg. If the name does not say, answer unknown.""",
    answer=Page,
    seconds=90,
)


def paise(printed: str) -> int | None:
    """What a printed price means. None if it is not one single price."""
    text = re.sub(r"(?i)₹|rs\.?|inr|/-|/=|\s", "", printed).rstrip(".")
    text = re.sub(r"(?<=\d),(?=\d{2,3})", "", text)
    if not re.fullmatch(r"\d{1,6}(\.\d{1,2})?", text):
        return None
    rupees, _, rest = text.partition(".")
    amount = int(rupees) * 100 + int(rest.ljust(2, "0") or 0)
    return amount if 0 < amount <= MOST_PRICE else None


def _tidy(text: str, most: int) -> str:
    """Capitals only where they belong: PANEER TIKKA becomes Paneer Tikka, and BBQ stays."""
    words = text.split()
    if text.isupper():
        words = [word if re.fullmatch(r"[^AEIOU]{2,3}", word) else word.capitalize() for word in words]
    return " ".join(words)[:most].strip()


def dishes_from(page: Page) -> list[ReadDish]:
    found = []
    for line in page.dishes:
        name = _tidy(line.name, 80)
        if not name:
            continue
        sizes = [(_tidy(size.name, 40), paise(size.price)) for size in line.sizes if size.name.strip()]
        clear = [(size, price) for size, price in sizes if price is not None]
        unclear = [size for size, price in sizes if price is None]
        price = clear[0][1] if clear else paise(line.price)
        check = None
        if not line.name_is_clear:
            check = "Name is not clear"
        if line.food == "unknown":
            check = "Marked as non-veg, because the menu does not say"
        if price is None:
            check = "Price is not clear"
        elif unclear:
            check = f"Price of {unclear[0]} is not clear. Add it later in Menu"
        found.append(
            ReadDish(
                name=name, category=_tidy(line.heading, 60) or NO_CATEGORY, price=price, check=check,
                food="non-veg" if line.food == "unknown" else line.food, sizes=clear if len(clear) > 1 else [],
            )
        )  # fmt: skip
    _look_at_odd_prices(found)
    return found


def _look_at_odd_prices(dishes: Sequence[ReadDish]) -> None:
    for category in {dish.category for dish in dishes}:
        priced = [dish for dish in dishes if dish.category == category and dish.price]
        if len(priced) < 4:
            continue
        usual = median(dish.price or 0 for dish in priced)
        for dish in priced:
            price = dish.price or 0
            if not dish.check and (price > usual * FAR_OFF or price * FAR_OFF < usual):
                dish.check = "Price looks unusual"


# ---------- sheets
COLUMNS = {
    "name": {"dish", "item", "name", "dish name", "item name", "product", "product name", "menu item"},
    "category": {"category", "section", "group", "heading", "item group", "category name"},
    "food": {"type", "food", "food type", "veg non veg", "veg nonveg", "diet", "veg"},
    "price": {"price", "rate", "amount", "mrp", "price rs", "rate rs", "selling price", "sale price", "price inr"},
}
SIZES = {"quarter", "half", "full", "small", "regular", "medium", "large"}


def dishes_in_sheet(content: bytes) -> list[ReadDish]:
    names, *rows = sheets.read(content, "dishes")
    heads = [" ".join(re.findall(r"[a-z]+", name.lower())) for name in names]
    place = {
        what: next((at for at, head in enumerate(heads) if head in known), None) for what, known in COLUMNS.items()
    }
    sizes = [(at, names[at]) for at, head in enumerate(heads) if head in SIZES]
    if place["name"] is None:
        raise refused("Kosh did not find the names of the dishes. The first row needs a column called Dish.")
    if place["price"] is None and not sizes:
        raise refused("Kosh did not find the prices. The first row needs a column called Price.")

    def cell(row: list[str], what: str) -> str:
        at = place[what]
        return row[at] if at is not None else ""

    page = Page(
        readable=True,
        dishes=[
            Line(
                name=cell(row, "name"), heading=cell(row, "category"), price=cell(row, "price"), food=_food(cell(row, "food"), cell(row, "name")),
                sizes=[Size(name=size, price=row[at]) for at, size in sizes if row[at]], food_is_marked=True, name_is_clear=True,
            )
            for row in rows
        ],
    )  # fmt: skip
    return dishes_from(page)


MEAT = re.compile(
    r"(?i)\b(non[ -]?veg|chicken|mutton|lamb|fish|prawns?|keema|gosht|murgh?|crab|beef|pork|bacon|meat)\b"
)
EGG = re.compile(r"(?i)\b(eggs?|anda|omelette)\b")


def _food(marked: str, name: str) -> Food:
    text = marked if marked.strip() else name
    return "non-veg" if MEAT.search(text) or marked.strip().lower() in ("n", "nv") else "egg" if EGG.search(text) else "veg"  # fmt: skip


# ---------- pages
def _pdf_pages(content: bytes) -> list[bytes]:
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            raise refused("This PDF has a password. Save it without one, or take photos of the menu.")
        if len(reader.pages) > MOST_PAGES:
            raise refused(f"This PDF has more than {MOST_PAGES} pages. Choose only the pages with the menu.")
        found = []
        for page in reader.pages:
            writer, made = PdfWriter(), io.BytesIO()
            writer.add_page(page)
            writer.write(made)
            found.append(made.getvalue())
        return found
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        raise refused("This PDF did not open. Save it again, or take photos of the menu.") from error


async def _open_import(context: Context) -> Row[Any] | None:
    return await context.tx.one("select * from menu.menu_imports where state = 'open' for update")


async def add_file(context: Context, name: str, content: bytes) -> None:
    """Another file for the menu that is being read. The first one starts it."""
    if len(content) > MOST_BYTES:
        raise Problem(413, "too-large", f"{name} is too large. Choose files of at most 5 MB.")
    kind = picture_type(content)
    pages: list[tuple[str, str, bytes | None, list[ReadDish]]]
    if kind or content.startswith(b"%PDF-"):
        ai.check_connected()
        if kind:
            pages = [(name, kind, content, [])]
        else:
            parts = await asyncio.to_thread(_pdf_pages, content)
            names = [name] if len(parts) == 1 else [f"{name}, page {number}" for number in range(1, len(parts) + 1)]
            pages = [(own, "application/pdf", part, []) for own, part in zip(names, parts, strict=True)]
            if any(len(part) > MOST_BYTES for part in parts):
                raise Problem(413, "too-large", f"{name} is too large. Take photos of its pages instead.")
    else:
        pages = [(name, "text/csv", None, await asyncio.to_thread(dishes_in_sheet, content))]

    started = await _open_import(context)
    import_id: UUID = started.id if started else uuid7()
    if started is None:
        await context.tx.run(
            "insert into menu.menu_imports (id, restaurant_id, person_id) values (:id, :restaurant, :person)",
            id=import_id, restaurant=context.restaurant_id, person=context.person,
        )  # fmt: skip
    there = await _pages(context, import_id)
    if len(there) + len(pages) > MOST_PAGES:
        raise refused(f"Kosh reads up to {MOST_PAGES} pages at a time. Save these first, then add the others.")
    for position, (own, content_type, page, dishes) in enumerate(pages, len(there) + 1):
        await context.tx.run(
            "insert into menu.menu_import_pages (id, restaurant_id, import_id, position, name, content_type, content, state, dishes)"
            " values (:id, :restaurant, :import, :position, :name, :type, :content, :state, cast(:dishes as jsonb))",
            id=uuid7(), restaurant=context.restaurant_id, position=position, name=_free_name(own, {row.name for row in there}),
            type=content_type, content=page, state="waiting" if page else "done", dishes=_json(dishes), **{"import": import_id},
        )  # fmt: skip
    await _start_next(context, import_id)
    context.changed("menu-import")


def _free_name(name: str, taken: set[str]) -> str:
    """Two photos from one phone can have the same name."""
    name = name[:180]
    number = 2
    free = name
    while free in taken:
        free, number = f"{name} ({number})", number + 1
    return free


def _json(dishes: Sequence[ReadDish]) -> str:
    return json.dumps([asdict(dish) for dish in dishes], ensure_ascii=False)


async def replace_page(context: Context, name: str, content: bytes) -> None:
    """A better photo of a page that was too blurry."""
    kind = picture_type(content)
    if kind is None or len(content) > MOST_BYTES:
        raise refused("Kosh takes JPG, PNG and WebP photos of at most 5 MB.")
    ai.check_connected()
    started = await _open_import(context)
    changed = started and await context.tx.run(
        "update menu.menu_import_pages set content = :content, content_type = :type, state = 'waiting', problem = null, tries = 0"
        " where import_id = :import and name = :name and state = 'blurry'",
        content=content, type=kind, name=name, **{"import": started.id},
    )  # fmt: skip
    if started is None or not changed:
        raise not_found("This page")
    await _start_next(context, started.id)
    context.changed("menu-import")


async def _start_next(context: Context, import_id: UUID) -> None:
    """One page at a time, so that a long menu does not keep everything else waiting."""
    waiting = [row for row in await _pages(context, import_id) if row.state in ("waiting", "reading")]
    if waiting and waiting[0].state == "waiting" and not any(row.state == "reading" for row in waiting):
        await context.tx.run("update menu.menu_import_pages set state = 'reading' where id = :id", id=waiting[0].id)
        await context.later("menu.read-page", page=str(waiting[0].id))


async def _pages(context: Context, import_id: UUID) -> Sequence[Row[Any]]:
    return await context.tx.all(
        "select id, name, state, dishes, problem, content_type from menu.menu_import_pages where import_id = :import order by position",
        **{"import": import_id},
    )


@job("menu.read-page")
async def read_page(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    """It may run twice: a page that was read already is left alone."""
    if restaurant is None:
        return
    async with database.transaction(restaurant) as tx:
        page = await tx.one(
            "update menu.menu_import_pages p set tries = tries + 1 from menu.menu_imports i"
            " where p.id = :id and p.state = 'reading' and i.id = p.import_id and i.state = 'open'"
            " returning p.id, p.import_id, p.content, p.content_type, p.tries",
            id=UUID(details["page"]),
        )
    if page is None:
        return
    problem, dishes = None, list[ReadDish]()
    try:
        answer = await ai.ask(database, restaurant, READ_PAGE, {}, [File(bytes(page.content), page.content_type)])
        dishes = dishes_from(answer) if answer.readable else []
    except ai.NoAnswer as error:
        if error.code == "ai-busy" and page.tries < MOST_TRIES:
            raise  # The job starts again a little later.
        problem = error.detail
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant)
        await tx.one("select id from menu.menu_imports where id = :id for update", id=page.import_id)
        await tx.run(
            "update menu.menu_import_pages set state = :state, dishes = cast(:dishes as jsonb), problem = :problem, content = null where id = :id",
            state="done" if dishes else "blurry", dishes=_json(dishes), problem=problem, id=page.id,
        )  # fmt: skip
        await _start_next(context, page.import_id)
        context.changed("menu-import", "setup")
    await context.after_saving()


# ---------- checking and saving
async def current(context: Context) -> tuple[Row[Any], Sequence[Row[Any]], list[tuple[str, ReadDish]]] | None:
    """The pages, and the dishes that are not on the menu yet, each with the name of its page."""
    row = await context.tx.one("select * from menu.menu_imports where state = 'open'")
    if row is None:
        return None
    pages = await _pages(context, row.id)
    dishes = [(page.name, ReadDish(**dish)) for page in pages for dish in page.dishes]
    _look_at_doubles([dish for _, dish in dishes])
    return row, pages, [(page, dish) for page, dish in dishes if UUID(dish.id) not in row.saved]


def _look_at_doubles(dishes: Sequence[ReadDish]) -> None:
    many = Counter(dish.name.lower() for dish in dishes)
    first: dict[str, ReadDish] = {}
    for dish in dishes:
        before = first.setdefault(dish.name.lower(), dish)
        if many[dish.name.lower()] > 1 and before.price != dish.price and not dish.check:
            dish.check = "Twice on the menu, with another price"


async def stop(context: Context) -> None:
    row = await _open_import(context)
    if row:
        await _finish(context, row.id, "stopped")
    context.changed("menu-import", "setup")


async def _finish(context: Context, import_id: UUID, state: str) -> None:
    await context.tx.run("update menu.menu_imports set state = :state where id = :id", state=state, id=import_id)
    await context.tx.run(
        "update menu.menu_import_pages set content = null where import_id = :import and content is not null",
        **{"import": import_id},
    )


async def save(context: Context, dishes: Sequence[ReadDish], usual_gst: str, *, goes_on: bool) -> tuple[int, int]:
    """Puts checked dishes on the menu: how many are new, and how many were changed. A dish with the same name is changed."""
    row = await _open_import(context)
    if row is None:
        raise not_found("This import")
    gst = {each.name.lower(): (each.name, each.gst) for each in await editing.categories(context)}
    there = {dish.name.lower(): (dish_id, dish) for dish_id, dish, _ in await editing.every_dish(context, context.outlet_id)}  # fmt: skip
    stations = await kitchen.stations(context)
    added = changed = 0
    # Of a dish that stands on two pages, the last one counts.
    for each in {dish.name.strip().lower(): dish for dish in dishes}.values():
        name, price = each.name.strip(), each.price
        if price is None:
            raise refused(f"Type the price of {name} first.")
        category, rate = gst.get(each.category.lower(), (each.category, usual_gst))
        gst.setdefault(each.category.lower(), (category, rate))
        sizes = [editing.Size(size, "", amount, {}) for size, amount in each.sizes]
        if known := there.get(name.lower()):
            dish_id, old = known
            if old.sizes and not sizes:
                # The menu knows more about it than the page. The first size is the usual one.
                sizes = [old.sizes[0]._replace(price=price), *old.sizes[1:]]
            wanted = old._replace(category=category, food=each.food, price=price, sizes=sizes)
            if wanted != old:
                await editing.save_dish(context, dish_id, wanted)
            changed += 1
        else:
            dish_id = UUID(each.id)
            station = kitchen.station_for(f"{category} {name}", stations)
            await add_dish(context, dish_id, name=name, category=category, price=price, food=each.food, gst=rate, station=station)  # fmt: skip
            if sizes:
                await editing.set_sizes_and_prices(context, dish_id, sizes[0], sizes)
            added += 1
    await context.tx.run(
        "update menu.menu_imports set saved = saved || cast(:saved as uuid[]) where id = :id",
        saved=[UUID(dish.id) for dish in dishes], id=row.id,
    )  # fmt: skip
    if not goes_on:
        await _finish(context, row.id, "saved")
    await audit.note(context, "menu.imported", after={"added": added, "changed": changed})
    context.changed("menu", "menu-import", "setup")
    return added, changed
