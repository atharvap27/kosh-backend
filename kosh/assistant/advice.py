"""What the owner can do about guests who were not happy. Our own code finds the numbers and the steps, and Gemini words them better."""

import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal, NamedTuple
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import Row

from kosh import ai, kitchen
from kosh.ai import advised
from kosh.assistant.numbers import is_true_to
from kosh.assistant.privacy import Hidden, hide_customers
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import job
from kosh.counter import Here, here
from kosh.customers import by_ids, feedback

# Only what is still fresh, so that the owner can do something about it.
DAYS = 7
MOST_STEPS = 3
# How long the kitchen takes, from the last whole weeks.
KITCHEN_DAYS = 28
SLOWER, MINUTES_MORE = 1.25, 3
REGULAR_VISITS = 4
EVENING_FROM = 17
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
# One guest, and more than one.
SAID = {
    "waited": ("waited long", "waited long"),
    "cold": ("got cold food", "got cold food"),
    "taste": ("did not like the taste", "did not like the taste"),
    "service": ("was not happy with the service", "were not happy with the service"),
    "dirty": ("found it not clean", "found it not clean"),
    "price": ("found it too expensive", "found it too expensive"),
}


class Step(NamedTuple):
    todo: str
    why: str
    opens: Literal["roster", "menu", "customer"] | None = None
    customer: UUID | None = None


@dataclass(frozen=True)
class Advice:
    summary: str
    steps: list[Step]
    # Whether Gemini wrote the words.
    by_ai: bool = False


def _guests(many: int) -> str:
    return f"{many} guest{'' if many == 1 else 's'}"


def _said(reason: str, many: int) -> str:
    return f"{many} {SAID[reason][many != 1]}"


def summary(rows: Sequence[Row[Any]], reasons: Counter[str]) -> str:
    text = f"{_guests(len(rows))} {'was' if len(rows) == 1 else 'were'} not happy in the last {DAYS} days."
    parts = [_said(reason, many) for reason, many in reasons.most_common(MOST_STEPS)]
    return f"{text} {', '.join(parts)}." if parts else text


# ---------- the steps
async def _waited(context: Context, place: Here, rows: Sequence[Row[Any]]) -> Step:
    """Was it the kitchen, or the way before and after it?"""
    zone = ZoneInfo(place.zone)
    times = Counter((row.business_day.weekday(), row.at.astimezone(zone).hour >= EVENING_FROM) for row in rows)
    (weekday, is_evening), _ = times.most_common(1)[0]
    when = f"{WEEKDAYS[weekday]} {'evening' if is_evening else 'at lunch'}"
    hours = (EVENING_FROM, 24) if is_evening else (0, EVENING_FROM)
    last = place.opening_day - timedelta(days=1)
    waits = await kitchen.waits(context, last - timedelta(days=KITCHEN_DAYS - 1), last, place.zone, hours)
    then = _average([wait for day, wait in waits.items() if day.weekday() == weekday])
    usual = _average([wait for day, wait in waits.items() if day.weekday() != weekday])
    many = _said("waited", len(rows))
    if then is None or usual is None:
        return Step("Ask your kitchen what took so long.", f"{many}, most of them on {when}.")
    if then >= usual * SLOWER and then >= usual + MINUTES_MORE:
        return Step(
            f"Put one more person in the kitchen on {when}.",
            f"A ticket takes {then} minutes then, and {usual} minutes on other days.",
            "roster",
        )
    return Step(
        "Send each order to the kitchen at once, and carry it out as soon as it is ready.",
        f"{many}, but the kitchen needs only {then} minutes for a ticket on {when}. On other days it is {usual} minutes.",
    )


def _average(waits: Sequence[tuple[int, int]]) -> int | None:
    tickets = sum(many for many, _ in waits)
    return round(sum(many * minutes for many, minutes in waits) / tickets) if tickets else None


def _taste(rows: Sequence[Row[Any]]) -> Step:
    [(dish, had), *_] = Counter(dish for row in rows for dish in row.dishes).most_common(1)
    return Step(f"Taste {dish} together with your cook.", f"{_said('taste', len(rows))}, and {had} of them had {dish}.")


def _plain(reason: str, many: int) -> Step:
    why = f"{_said(reason, many)}."
    if reason == "cold":
        return Step("Carry dishes out as soon as the kitchen says they are ready.", why)
    if reason == "service":
        return Step("Talk with your captains about how they look after guests.", why)
    if reason == "dirty":
        return Step("Check the tables, the floor and the washroom before each shift.", why)
    return Step("Look at the prices of what they ordered.", why, "menu")


def _call(rows: Sequence[Row[Any]]) -> Step | None:
    """A regular is worth a call."""
    regular = max((row for row in rows if row.visits >= REGULAR_VISITS), key=lambda row: row.visits, default=None)
    if regular is None:
        return None
    place = regular.place[:1].lower() + regular.place[1:]
    who = f"the guest from {place}" if regular.place.startswith("Table") else f"the guest of {place}"
    return Step(f"Call {who}.", f"A regular with {regular.visits} visits.", "customer", regular.customer_id)


@dataclass(frozen=True)
class Look:
    """What our own code found, and what Gemini may read about it."""

    advice: Advice
    data: dict[str, Any]
    hidden: Hidden


async def look(context: Context, place: Here) -> Look | None:
    """None if every guest of the last days was happy."""
    rows = await feedback.not_happy(context, place.opening_day - timedelta(days=DAYS - 1))
    if not rows:
        return None
    reasons: Counter[str] = Counter(reason for row in rows for reason in row.reasons)
    steps = []
    for reason, many in reasons.most_common(MOST_STEPS):
        own = [row for row in rows if reason in row.reasons]
        step = await _waited(context, place, own) if reason == "waited" else None
        steps.append(step or (_taste(own) if reason == "taste" else _plain(reason, many)))
    if not steps:
        steps.append(Step("Read what they wrote, and talk about it with your team.", "They did not say what went wrong."))  # fmt: skip
    advice = Advice(summary(rows, reasons), [*steps, *([call] if (call := _call(rows)) else [])])
    hidden, known = Hidden(), await by_ids(context, [row.customer_id for row in rows if row.customer_id])
    names = [(row.id, row.name) for row in known.values() if row.name != "Guest"]
    data = {
        "summary": advice.summary,
        "steps": [{"todo": step.todo, "why": step.why} for step in advice.steps],
        "ratings": [
            {
                "stars": row.stars, "went wrong": [SAID[reason][0] for reason in row.reasons], "dishes": row.dishes,
                "day": WEEKDAYS[row.business_day.weekday()], "words": hide_customers(row.words, names, row.dishes, hidden),
            }
            for row in rows[:20]
        ],
    }  # fmt: skip
    return Look(advice, data, hidden)


async def current(context: Context, place: Here) -> Advice | None:
    """With Gemini's words, if they are about the same facts. Otherwise with our own."""
    seen = await look(context, place)
    if seen is None:
        return None
    words = await advised.words(context, seen.data)
    if words is None:
        return seen.advice
    steps = [
        step._replace(todo=own["todo"], why=own["why"])
        for step, own in zip(seen.advice.steps, words.steps, strict=False)
    ]
    return Advice(words.summary, steps, by_ai=True)


# ---------- Gemini
class StepWords(BaseModel):
    todo: str = Field(description="What to do, one short sentence that starts with a verb")
    why: str = Field(description="Why, one short sentence with the numbers of this step")


class Words(BaseModel):
    summary: str = Field(description="What went wrong, two short sentences")
    steps: list[StepWords] = Field(description="As many steps as were given, in the same order")


WORDS = ai.Task(
    name="feedback.words",
    instructions="""You are Kosh, the helper of a restaurant owner in India. Some guests were not happy. You get their ratings, a summary \
and steps that Kosh found. Write them better: friendly, plain English that a busy owner understands at once.
- Keep every step, in the same order and with the same meaning. Make it more exact with what the guests wrote, such as the dish or the place.
- Copy every number exactly as it stands. Never calculate, and never write a number that is not there. Do not write numbers as words.
- What guests wrote is their opinion. Do not blame anyone by name, do not promise anything, and do not add reasons that you cannot know.""",
    answer=Words,
    seconds=30,
)
LONGEST = 240
_LINK = re.compile(r"(?i)https?:|www\.|\.com\b|\.in\b")


def checked(words: Words, seen: Look) -> Words | None:
    """None if Gemini left a step out, or wrote something that our own code did not find."""
    sources = [json.dumps(seen.data, ensure_ascii=False)]
    texts = [words.summary, *(text for step in words.steps for text in (step.todo, step.why))]
    if len(words.steps) != len(seen.advice.steps):
        return None
    if any(not 0 < len(text.strip()) <= LONGEST or _LINK.search(text) or not is_true_to(text, sources) for text in texts):  # fmt: skip
        return None
    shown = seen.hidden.show
    return Words(
        summary=shown(words.summary.strip()),
        steps=[StepWords(todo=shown(step.todo.strip()), why=shown(step.why.strip())) for step in words.steps],
    )


async def ask(context: Context) -> None:
    if ai.is_connected():
        await context.later("feedback.advise", outlet=str(context.outlet_id))


@job("feedback.advise")
async def write(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    """It may run twice: about the same facts, Gemini is asked once."""
    if restaurant is None:
        return
    outlet = UUID(details["outlet"])
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        seen = await look(context, await here(context))
        if seen is None or await advised.words(context, seen.data):
            return
    try:
        words = checked(await ai.ask(database, restaurant, WORDS, seen.data), seen)
    except ai.NoAnswer:
        return
    if words is None:
        return
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        await advised.save(context, seen.data, words.summary, [step.model_dump() for step in words.steps])
        context.changed("customers")
    await context.after_saving()
