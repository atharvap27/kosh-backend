"""Menus with known dishes and prices. A dish is right if its name and its price are right."""

import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from kosh import ai
from kosh.ai.gemini import File
from kosh.core.database import Database
from kosh.core.files import picture_type
from kosh.menu.importing import READ_PAGE, ReadDish, dishes_from

FOLDER = Path(__file__).with_name("menus")
GROUPS = {
    "photo": "printed menus, photographed with a phone",
    "real": "menus of real restaurants",
    "hard": "blurred, dark, crumpled or cut off",
}


class Line(NamedTuple):
    words: tuple[str, ...]
    price: int | None
    # Kosh asks someone to look at it.
    is_doubtful: bool = False


class Score(NamedTuple):
    right: int
    dishes: int
    # Wrong, missing or invented without a warning, which is what hurts.
    unnoticed: list[str]


def _words(*texts: str) -> tuple[str, ...]:
    """Without capitals, punctuation, the order of the words, and notes such as "(6 pieces)"."""
    text = re.sub(r"\([^)]*\)", " ", " ".join(texts))
    return tuple(sorted(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold())))


def _lines(dishes: Sequence[ReadDish]) -> Iterator[Line]:
    for dish in dishes:
        prices: Sequence[tuple[str, int | None]] = dish.sizes or [("", dish.price)]
        for size, price in prices:
            yield Line(_words(dish.name, size), price, dish.check is not None)


def score(expected: Sequence[Sequence[Any]], dishes: Sequence[ReadDish]) -> Score:
    read = list(_lines(dishes))
    missing, right = [], 0
    for name, size, price in expected:
        found = next((line for line in read if line.price == price and line.words == _words(name, size)), None)
        if found:
            read.remove(found)
            right += 1
        else:
            missing.append((f"{name} {size}".strip(), _words(name, size), price))
    doubtful = {line.words for line in read if line.is_doubtful}
    unnoticed = [f"{name}, {price // 100}" for name, words, price in missing if words not in doubtful]
    # One price for a choice may come back as one dish for each. Those are not invented.
    prices = Counter(price for *_, price in expected)
    invented = [line for line in read if not line.is_doubtful and line.price not in prices]
    unnoticed += [f"not on the menu: {' '.join(line.words)}, {(line.price or 0) // 100}" for line in invented]
    return Score(right, len(expected) + len(invented), unnoticed)


def cases(group: str) -> list[tuple[Path, list[list[Any]]]]:
    folder = FOLDER / "private" if group == "real" else FOLDER
    file = folder / "cases.json"
    if not file.exists():
        return []
    return [(folder / each["file"], each["dishes"]) for each in json.loads(file.read_text("utf-8")) if each["group"] == group]  # fmt: skip


async def read(database: Database, restaurant: Any, path: Path) -> list[ReadDish]:
    content = path.read_bytes()
    file = File(content, picture_type(content) or "application/pdf")
    return dishes_from(await ai.ask(database, restaurant, READ_PAGE, {}, [file]))
