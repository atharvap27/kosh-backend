"""Fixed answers in place of Gemini's, for tests and for a laptop without internet. Settings allow it only there."""

import io
import re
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


# The first one that fits a question counts.
WORDS: list[tuple[str, dict[str, str]]] = [
    (r"other restaurant|next door", {"cannot": "other-restaurants"}),
    (r"earns?|salary", {"cannot": "staff-pay"}),
    (r"stopped coming|nahi aaye", {"what": "guests-away"}),
    (r"\[customer-", {"what": "one-guest"}),
    (r"owe|supplier", {"what": "supplier-dues"}),
    (r"spend|spent|kharch|खर्च", {"what": "spending", "when": "this-month"}),
    (r"captain|staff", {"what": "staff", "when": "this-month"}),
    (r"runs? out|khatam", {"what": "stock"}),
    (r"most|dish|biki", {"what": "dishes", "by": "number", "when": "this-month"}),
    (r"sales?|made?|make|bikri|bika|बिक्री", {"what": "sales"}),
]
TIMES = [(r"yesterday|\bkal\b|कल", "yesterday"), (r"last week|pichhle hafte", "last-week"), (r"week|hafte|हफ़्ते", "this-week"), (r"month|mahine|महीने", "this-month"), (r"today|\baaj\b|आज", "today")]  # fmt: skip


def _choose(data: Data, _: Sequence[File]) -> dict[str, object]:
    """Goes by single words, so that it needs no Gemini. It only has to be good enough for tests and for a first look."""
    question = str(data["question"])
    language = "hindi" if re.search("[ऀ-ॿ]", question) else "hinglish" if re.search(r"(?i)\b(kitn\w|kal|aaj|kaunsi|hafte|sabse|karo)\b", question) else "english"  # fmt: skip
    chosen: dict[str, object] = {"language": language, "lookups": [], "price": None, "order": None, "cannot": ""}
    outlet = next((name for name in data["outlets"] if name.lower() in question.lower()), "")
    dish = next(
        (name for name in sorted(data["dishes"], key=len, reverse=True) if name.lower() in question.lower()), ""
    )
    price = re.search(r"(?i)\bto ₹?\s*(\d+)", question)
    if price and dish:
        return chosen | {"price": {"dish": dish, "outlet": outlet or "all", "how": "to", "amount": float(price[1])}}
    if re.search(r"(?i)\border\b|ऑर्डर", question):
        wanted = [{"item": name, "quantity": 0} for name in data["stock items with their unit"] if name.split(",")[0].lower() in question.lower()]  # fmt: skip
        return chosen | {"order": {"outlet": outlet, "supplier": "", "items": wanted}}
    found = {"what": "one-dish"} if dish else next((found for words, found in WORDS if re.search(f"(?i){words}", question)), {"cannot": "unclear"})  # fmt: skip
    if "cannot" in found:
        return chosen | found
    when = next((when for words, when in TIMES if re.search(f"(?i){words}", question)), found.get("when", "today"))
    hidden = re.search(r"\[customer-\d+\]", question)
    lookup = {"weekday": "", "first": "", "last": "", "outlet": outlet, "name": dish or (hidden[0] if hidden else ""), "from_hour": 0, "to_hour": 24, "order": "most", "by": "money"}  # fmt: skip
    return chosen | {"lookups": [lookup | found | {"when": when}]}


def _write(data: Data, _: Sequence[File]) -> dict[str, object]:
    return {"text": data["plain answer"], "next": ["Which dish sold most this month?", "What runs out soon?"]}


def _post(data: Data, _: Sequence[File]) -> dict[str, object]:
    offer, place = data["offer"], f"{data['restaurant']}, {data['outlet']}"
    return {
        "headline": offer.split(" at ₹")[0][:40], "lines": data["outlet"], "headline_hindi": "ख़ास आपके लिए", "lines_hindi": data["outlet"],
        "caption": f"{offer}. Come hungry, leave happy. Only at {place}.", "caption_hindi": f"{offer}। भूखे आइए, ख़ुश होकर जाइए। {place}.",
    }  # fmt: skip


def _suggest(data: Data, _: Sequence[File]) -> dict[str, object]:
    """Takes every finding of our own code, and says how the sales are."""
    sales = data["facts"]["F1"]
    nothing = {
        "steps": [],
        "dishes": [],
        "text": "",
        "price": 0,
        "new_dish": None,
        "measure": "sales",
        "measure_dish": "",
        "measure_reason": "",
    }
    found = data["findings of Kosh's own code"]
    return {
        "insights": [{"text": f"{sales['bills']} bills came to {sales['sales with GST (what people mean by sales)']} in the last weeks.", "tone": "neutral", "facts": ["F1"]}],
        "ideas": [
            nothing | {"area": "sales", "title": name, "reason": "", "why": "", "saw": [{"fact": name, "says": ""}], "action": "use-finding", "finding": name}
            for name in (found if isinstance(found, dict) else [])
        ],
    }  # fmt: skip


def _win_back(data: Data, _: Sequence[File]) -> dict[str, object]:
    """The first guest gets a present, the others only words."""
    return {
        "messages": [
            {"guest": key, "reason": f"{guest['visits so far']} visits so far, and a usual bill of ₹{guest['average bill in rupees']}.", "percent": None if number else 10,
             "message": f"Hello {{name}}, it has been a while! {'We miss you.' if number else 'Here is 10% off your next bill until ' + data['a present is valid until'] + '.'} {data['restaurant']}"}
            for number, (key, guest) in enumerate(data["guests"].items())
        ]
    }  # fmt: skip


def _recipes(data: Data, _: Sequence[File]) -> dict[str, object]:
    """Every dish is made of one thing with its own name, and onions."""
    onions = {"name": "Onions", "unit": "kg", "amount": 80, "kind": "Vegetables"}
    return {
        "recipes": [
            {"dish": key, "note": "", "parts": [{"name": f"{dish['name']} mix", "unit": "kg", "amount": 150, "kind": "Dry goods"}, onions]}
            for key, dish in data["dishes"].items()
        ]
    }  # fmt: skip


def _talk(data: Data, _: Sequence[File]) -> dict[str, object]:
    """First an offer with the first dish of the menu, then a post about whatever the owner says."""
    menu = next(fact["menu"] for fact in data["facts"].values() if "menu" in fact)
    said, name = data["the owner says now"], menu[0].split(" (")[0]
    if isinstance(data["talk so far"], str):
        option = {
            "title": f"{name} evening",
            "why": "Few guests order it.",
            "offer": f"{name}, Monday 7 to 9 pm",
            "dishes": [name],
            "price": 0,
        }
        return {"lookups": [], "reply": "I would put this dish first.", "options": [option], "post": None}
    offer = said[:110]
    return {
        "lookups": [], "reply": "Here is your post.", "options": [],
        "post": {
            "offer": offer, "headline": "Come hungry", "lines": data["restaurant"]["outlet"] or "Today", "headline_hindi": "भूखे आइए", "lines_hindi": "आज",
            "caption": f"{offer}. Come hungry, leave happy.", "caption_hindi": f"{offer}। भूखे आइए, ख़ुश होकर जाइए।", "tags": ["Kosh", "GoodFood"],
            "art": {"layout": "photo-round", "background": "#3b0d0c", "ink": "#fff4dc", "accent": "#ffb338", "motif": "steam", "typeface": "modern", "kicker": "This week", "badge": "",
                    "dishes": [name], "picture": f"A plate of {name} on a wooden table"},
        },
    }  # fmt: skip


ANSWERS: dict[str, Callable[[Data, Sequence[File]], Mapping[str, object]]] = {
    "menu.page": _menu_page, "ask.choose": _choose, "ask.write": _write, "post.words": _post,
    "feedback.words": lambda data, _: {"summary": data["summary"], "steps": data["steps"]},
    "customers.win-back": _win_back, "stock.recipes": _recipes, "post.talk": _talk,
    "dish.looks": lambda data, _: {"looks": [{"dish": key, "shows": f"{dish['name']} in a round bowl"} for key, dish in data["dishes"].items()]},
    "agent.look": lambda *_: {"noticed": [], "lookups": []}, "agent.suggest": _suggest,
}  # fmt: skip


def answer(task: str, data: Data, files: Sequence[File]) -> Mapping[str, object]:
    return ANSWERS[task](data, files)
