"""What Kosh reads before it thinks: facts from fixed look-ups, what it suggested before, and what it learned from that."""

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from kosh import restaurants
from kosh.ai import ideas, lessons
from kosh.ai.ideas import Idea
from kosh.assistant.ideas import offers
from kosh.assistant.lookups import look_up
from kosh.assistant.privacy import Hidden
from kosh.assistant.queries import Block, Lookup
from kosh.billing import figures
from kosh.billing.figures import Period
from kosh.core.context import Context
from kosh.counter import Here
from kosh.menu import editing
from kosh.menu.editing import Dish

DAYS = 28
# With fewer bills there is nothing to see yet.
ENOUGH_BILLS = 10
FIRST = [
    "sales", "hours", "kinds", "feedback", "waiting", "menu", "together", "given-away", "food-cost", "wastage", "guests", "guests-away",
    "waitlist",
]  # fmt: skip
# These lists have the names of customers in them, so they are not kept with an idea.
WITH_NAMES = {"guests", "guests-away", "one-guest"}
# More would only make a long list that nobody reads.
MOST_WAITING = 6


@dataclass
class Fact:
    about: str
    facts: dict[str, object]
    # What the owner sees. Gemini does not.
    blocks: list[Block]
    link: tuple[str, str] | None

    def text(self) -> str:
        return json.dumps(self.facts, ensure_ascii=False)


@dataclass
class Known:
    """All that Gemini may read about one outlet, and what our own code needs to check its answer."""

    place: Here
    every: list[tuple[UUID, str]]
    menu: dict[str, tuple[UUID, Dish]]
    findings: dict[str, Idea]
    # By a short name, so that Gemini can say what an idea comes from.
    facts: dict[str, Fact] = field(default_factory=dict)
    lessons: dict[str, str] = field(default_factory=dict)
    earlier: list[str] = field(default_factory=list)
    # What waits, runs or was dismissed: not again now.
    not_now: set[tuple[str, str]] = field(default_factory=set)
    room: int = MOST_WAITING
    coming: str = ""
    hidden: Hidden = field(default_factory=Hidden)

    def data(self) -> dict[str, object]:
        details = self.place.details
        return {
            "restaurant": {
                "name": details.name, "outlet": dict(self.every).get(self.place.outlet, ""), "outlets": [name for _, name in self.every],
                "today": f"{self.place.calendar_day:%A %d %B %Y}", "coming up": self.coming or "no festival in the next days",
            },
            "facts": {name: {"about": fact.about} | fact.facts for name, fact in self.facts.items()},
            "findings of Kosh's own code": {name: f"{idea.title}. {idea.reason} {idea.why}" for name, idea in self.findings.items()} or "none",
            "suggested before": self.earlier or "nothing yet",
            "what Kosh learned here": self.lessons or "nothing yet",
            "how many new ideas at most": self.room,
        }  # fmt: skip


def lookup_of(what: str, first: date, last: date) -> Lookup:
    return Lookup.model_validate({
        "what": what, "when": "dates", "weekday": "", "first": first.isoformat(), "last": last.isoformat(), "outlet": "", "name": "",
        "order": "most", "by": "money", "from_hour": 0, "to_hour": 24,
    })  # fmt: skip


async def add(context: Context, known: Known, lookup: Lookup) -> None:
    found = await look_up(context, lookup, known.every, known.hidden)
    known.facts[f"F{len(known.facts) + 1}"] = Fact(
        found.about, found.facts, [] if lookup.what in WITH_NAMES else found.blocks, found.link
    )


def _earlier(row: Any) -> str:
    said = {
        "waiting": "waits for the owner",
        "approved": f"approved on {row.decided_on}",
        "dismissed": f"dismissed: {row.because}",
    }
    return f"{row.title} ({said[row.state]})"  # fmt: skip


async def gather(context: Context, place: Here, findings: list[Idea]) -> Known | None:
    """None if there are too few bills to say anything."""
    if not await has_enough_bills(context, place):
        return None
    known = await begin(context, place, findings)
    await add_all(context, known, FIRST)
    return known


def _last_weeks(place: Here) -> Period:
    last = place.opening_day - timedelta(days=1)
    return Period([place.outlet], last - timedelta(days=DAYS - 1), last)


async def has_enough_bills(context: Context, place: Here) -> bool:
    bills: int = (await figures.sales(context, _last_weeks(place)))[place.outlet].bills
    return bills >= ENOUGH_BILLS


async def add_all(context: Context, known: Known, about: Iterable[str]) -> None:
    period = _last_weeks(known.place)
    for what in about:
        await add(context, known, lookup_of(what, period.first, period.last))


async def begin(context: Context, place: Here, findings: list[Idea]) -> Known:
    """Without any facts."""
    not_now = await ideas.forget_old(context, place.opening_day)
    known = Known(
        place, list(await restaurants.outlets(context)),
        {dish.name: (own, dish) for own, dish, _ in await editing.every_dish(context, place.outlet)},
        {f"X{number}": idea for number, idea in enumerate(findings, 1)},
        lessons={f"L{number}": row.lesson for number, row in enumerate(await lessons.every(context), 1)},
        earlier=[_earlier(row) for row in await ideas.of_outlet(context)], not_now=set(not_now),
        room=max(0, MOST_WAITING - sum(state == "waiting" for state in not_now.values())),
    )  # fmt: skip
    soon = offers.festival_soon(place.calendar_day)
    known.coming = f"{soon[1]} on {soon[0]:%A %d %B}" if soon else ""
    return known
