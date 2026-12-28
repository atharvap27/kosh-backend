"""Fixed answers in place of Gemini's, for tests and for a laptop without internet. Settings allow it only there."""

import io
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from PIL import Image

from kosh.ai.gemini import File

type Data = Mapping[str, Any]


def _line(name: str, heading: str, price: str, food: str = "veg", **more: object) -> dict[str, object]:
    sizes = [{"name": size, "price": amount} for size, amount in more.pop("sizes", {}).items()]  # type: ignore[attr-defined]
    return {"name": name, "heading": heading, "price": price, "sizes": sizes, "food": food, "food_is_marked": True, "name_is_clear": True} | more  # fmt: skip


MENU = [
    _line("PANEER TIKKA", "STARTERS", "₹280"),
    _line("Dahi Ke Kebab", "STARTERS", ""),
    _line("Chicken 65", "STARTERS", "260/-", "non-veg"),
    _line("Dal Makhani", "MAIN COURSE", "", sizes={"Half": "150", "Full": "260"}),
    _line("Egg Curry", "MAIN COURSE", "190", "egg"),
    _line("Chef's Special", "MAIN COURSE", "350", "unknown"),
    _line("Jeera Rice", "RICE", "140"),
    _line("Masala Chai", "DRINKS", "30"),
]


def _menu_page(_: Data, files: Sequence[File]) -> dict[str, object]:
    """Always the same menu. A picture of one colour counts as too blurry."""
    [file] = files
    if file.content_type.startswith("image/"):
        with Image.open(io.BytesIO(file.content)) as picture:
            low, high = picture.convert("L").getextrema()
            if int(high) - int(low) < 16:  # type: ignore[arg-type]
                return {"readable": False, "dishes": []}
    return {"readable": True, "dishes": MENU}


ANSWERS: dict[str, Callable[[Data, Sequence[File]], dict[str, object]]] = {"menu.page": _menu_page}


def answer(task: str, data: Data, files: Sequence[File]) -> dict[str, object]:
    return ANSWERS[task](data, files)
