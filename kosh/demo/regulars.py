"""Guests of the sample restaurant whom it knows by name. Bills without a name in the file become theirs, so each has a habit of their own."""

import random
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kosh.demo.history import Past

FIRST = [
    "Aarti", "Nikhil", "Sneha", "Rahul", "Meera", "Karan", "Divya", "Sanjay", "Ritu", "Aditya", "Pallavi", "Imtiyaz", "Swati", "Manish", "Kavya", "Tushar",
    "Shweta", "Gaurav", "Nandini", "Faisal", "Rekha", "Siddharth", "Ayesha", "Mahesh", "Tara", "Rohit", "Lakshmi", "Varun", "Sunil", "Ishita", "Abhay", "Jyoti",
    "Deepa", "Zubin", "Omkar", "Hema", "Yash", "Charu", "Naveen", "Smita",
]  # fmt: skip
LAST = [
    "Kulkarni", "Shah", "Patil", "Menon", "Gupta", "Pawar", "Reddy", "Bose", "Joshi", "Sheikh", "Chavan", "Rao", "Jain", "Deshpande", "Pillai", "Kapoor",
    "Mistry",
]  # fmt: skip
# Dishes that people come back for: codes of the menu.
FAVOURITES = [301, 201, 203, 101, 502, 105, 106, 304]
FADED = 12
# How the last visit of some of those ended who do not come any more.
LAST_WORDS: list[tuple[int, list[str], str]] = [
    (2, ["cold", "waited"], "Naan was cold and we waited long for the rest."),
    (3, ["waited"], "The bill took forever, we were late for our film."),
    (2, ["service"], "Nobody came to our table for ten minutes."),
    (3, ["taste"], "The dal was much too salty this time."),
]


@dataclass(frozen=True)
class Regular:
    name: str
    mobile: str
    favourite: int
    # Usual days between two visits, the first visit, and the last one: days before the day of the sample.
    every: int
    first: int
    last: int
    agreed: bool
    said: tuple[int, list[str], str] | None


def _make() -> list[Regular]:
    chance = random.Random("regulars")  # noqa: S311 - always the same sample
    made = []
    for number, first in enumerate(FIRST):
        faded = number < FADED
        made.append(
            Regular(
                name=f"{first} {LAST[number * 7 % len(LAST)]}", mobile=f"98900{number * 1373 % 100_000:05}",
                favourite=FAVOURITES[number % len(FAVOURITES)], every=chance.randint(4, 9 if faded else 16),
                first=chance.randint(80, 95) if faded else chance.randint(15, 95), last=chance.randint(26, 50) if faded else 0,
                agreed=number % 5 != 4, said=LAST_WORDS[number] if number < len(LAST_WORDS) else None,
            )
        )  # fmt: skip
    return made


REGULARS = _make()
SAID = {regular.mobile: regular.said for regular in REGULARS if regular.said}


def customers(today: date) -> list[dict[str, Any]]:
    """In the shape of the file."""
    return [
        {
            "name": each.name, "mobile": each.mobile, "note": "", "birthday": None, "agreed": each.agreed, "points": each.first * 4 // each.every,
            "visits": (each.first - each.last) // each.every, "daysAgo": each.last, "since": (today - timedelta(days=each.first)).isoformat(),
        }
        for each in REGULARS
    ]  # fmt: skip


def with_names(bills: list[Past]) -> list[Past]:
    """Every few days a bill with their favourite dish is theirs."""
    chance = random.Random("visits")  # noqa: S311 - always the same sample
    free: defaultdict[tuple[int, int], list[int]] = defaultdict(list)
    for place, bill in enumerate(bills):
        if bill.mobile is None and bill.change is None:
            for code in set(bill.dishes[::2]) & set(FAVOURITES):
                free[bill.ago, code].append(place)
    named = list(bills)
    for each in REGULARS:
        ago = each.first
        while ago >= each.last:
            for day in (ago, ago - 1, ago + 1):
                places = [place for place in free[day, each.favourite] if named[place].mobile is None]
                if places and each.last <= day:
                    place = chance.choice(places)
                    named[place] = named[place]._replace(mobile=each.mobile)
                    break
            ago -= max(2, each.every + chance.randint(-1, 1))
    return named
