"""Kosh writes to customers who stopped coming: to each about their own habits, never one text for all. The owner sends them."""

import json
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import structlog
from pydantic import BaseModel, Field
from sqlalchemy import Row

from kosh import ai, menu
from kosh.assistant.numbers import is_true_to
from kosh.assistant.privacy import HIDDEN, Hidden, hide_customers
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import job
from kosh.counter import Here, here
from kosh.customers import invitations, people
from kosh.customers.invitations import Rhythm, Written

MOST = 10
VALID_DAYS = 21
MOST_PERCENT = 20
LONGEST_MESSAGE, LONGEST_REASON = 600, 300
NAME = "{name}"
VALID = "a present is valid until"
# Kosh writes by itself when so many days went by, with the look of the night.
EVERY_DAYS = 7


@dataclass(frozen=True)
class Missing:
    """Someone who is missing, and what the restaurant loses with them."""

    row: Row[Any]
    rhythm: Rhythm

    @property
    def a_month(self) -> int:
        """What they usually spent in a month."""
        return round(people.average(self.row) * 30 / (self.rhythm.every or 30))


async def missing(context: Context, place: Here) -> list[Missing]:
    """The most valuable first, with those who did not agree to messages."""
    rhythms = await invitations.rhythms(context, place.day)
    rows = await people.everyone(context, place.zone, place.day)
    return sorted(
        (Missing(row=row, rhythm=rhythms[row.id]) for row in rows if row.id in rhythms), key=lambda each: -each.a_month
    )


# ---------- what Gemini reads
def _past(rows: Sequence[Row[Any]]) -> list[dict[str, Any]]:
    """What came of older messages, so that Kosh gets better at them."""
    sent: defaultdict[int | None, list[Row[Any]]] = defaultdict(list)
    for row in rows:
        if row.state == "sent":
            sent[row.percent].append(row)
    return [
        {
            "present": f"{percent}% off" if percent else "none", "messages sent": len(group),
            "guests who came back": sum(row.came_back is not None for row in group),
            "a message that worked": next((_plain(row) for row in group if row.came_back), "none yet"),
        }
        for percent, group in sent.items()
    ]  # fmt: skip


def _plain(row: Row[Any]) -> str:
    text: str = row.message
    for word in row.name.split():
        text = re.sub(rf"(?i)\b{re.escape(word)}\b", NAME, text)
    return text


async def _guest(context: Context, place: Here, each: Missing, dishes: Sequence[str]) -> dict[str, Any]:
    row = each.row
    likes = [favourite.dish for favourite in await people.favourites(context, row.id, place.day)]
    rating = await invitations.last_rating(context, row.id)
    facts: dict[str, Any] = {
        "visits so far": row.visits, "days since the last visit": each.rhythm.away,
        "usual days between two visits": each.rhythm.every or "not known",
        "average bill in rupees": round(people.average(row) / 100) or "not known", "usually has": likes or "not known",
        "usually comes": "for lunch on weekdays" if row.weekday_lunch else "not known", "loyalty points": row.points,
    }  # fmt: skip
    if rating:
        words = hide_customers(rating.words, [(row.id, row.name)], dishes, Hidden())
        facts["last rating"] = {"stars": rating.stars, "went wrong": rating.reasons, "words": words}
    return facts


# ---------- Gemini
class Message(BaseModel):
    guest: str = Field(description="The key of the guest, such as G1")
    reason: str = Field(description="For the owner: why write to this guest now, one or two short sentences")
    percent: int | None = Field(description="Percent off the next bill, or null for a message without a present")
    message: str = Field(description="What the owner sends on WhatsApp")


class Messages(BaseModel):
    messages: list[Message]


WRITE = ai.Task(
    name="customers.win-back",
    instructions=f"""You are Kosh, the helper of a restaurant owner in India. These guests used to come and stopped. Write each of them \
one WhatsApp message from the restaurant that makes them want to come again.
- Think about each guest first: how they come, what they have, how much they spend, what went wrong the last time. Then decide what fits. \
No two messages may be the same with another dish in it.
- If something went wrong on the last visit, say sorry for exactly that first, and do not promise what nobody checked.
- A present costs the restaurant money. Give one only where it helps: guests who spend a lot, or who were not happy. For the others a warm \
message without a present is better. Never go above the highest percent that you are given. Learn from what came of older messages.
- Start with a greeting and {NAME}, which Kosh replaces with the name. If there is a present, say the percent and copy the date from \
"{VALID}". A message without a present has no date.
- 2 to 4 short sentences, simple warm English like a real owner writes, at most one emoji. End with the name of the restaurant.
- Never say how often they came, how long they were away in days, or what they spent: that feels like being watched. "It has been a while" is fine.
- The reason is for the busy owner, who knows this guest: say what is special and why now, such as "Came about every 6 days for Butter Chicken. \
The last time the naan was cold, and that was 40 days ago." Never repeat the names of the fields, and never write the key of the guest.
- Copy numbers exactly as they stand, never write numbers as words in a message, and name only dishes that you are given.""",
    answer=Messages,
    thinking="medium",
    seconds=90,
    is_hard=True,
)
log = structlog.get_logger("kosh")
_KEY = re.compile(r"\bG\d+\b")
_LINK = re.compile(r"(?i)https?:|www\.|\.com\b|\.in\b")


def checked(
    answer: Messages, guests: dict[str, UUID], data: dict[str, Any], most_percent: int
) -> tuple[dict[str, Written], dict[str, list[str]]]:
    """What the owner may send, and what is wrong with the others."""
    good, mistakes = dict[str, Written](), dict[str, list[str]]()
    for each in answer.messages:
        text, reason, percent = each.message.strip(), each.reason.strip(), each.percent or None
        customer = guests.get(each.guest)
        facts = json.dumps(data["guests"].get(each.guest), ensure_ascii=False)
        rules = {
            "an unknown guest": customer is not None and each.guest not in good,
            "the name is not there once": text.count(NAME) == 1,
            "something else in curly brackets": "{" not in text.replace(NAME, ""),
            "too long or empty": 0 < len(text) <= LONGEST_MESSAGE and 0 < len(reason) <= LONGEST_REASON,
            "too much off": percent is None or 0 < percent <= most_percent,
            f"the date of the present must be {data[VALID]}": percent is None or data[VALID] in text,
            "a date without a present": percent is not None or data[VALID] not in text,
            "the percent is not in the message": percent is None or f"{percent}%" in text,
            "a link or a hidden name": not any(pattern.search(text + reason) for pattern in (_LINK, HIDDEN)),
            "a number in the message": is_true_to(text, [str(percent or ""), data[VALID]]),
            "the key of the guest": not _KEY.search(text + reason),
            "a number in the reason that is not in the facts": is_true_to(reason, [facts, str(percent or "")]),
        }
        wrong = [rule for rule, is_kept in rules.items() if not is_kept]
        if wrong or customer is None:
            log.info("message left out", wrong=wrong, message=text, reason=reason, percent=percent)
            mistakes[each.guest] = wrong
            continue
        good[each.guest] = Written(customer, reason, percent, text)
    return good, {guest: wrong for guest, wrong in mistakes.items() if guest in guests and guest not in good}


def shown(row: Row[Any]) -> str:
    """The message as the guest reads it."""
    name = row.name.split()[0] if row.name != "Guest" else "there"
    text: str = row.message
    return text.replace(NAME, name)


async def ask(context: Context) -> bool:
    """False if Kosh is writing already."""
    if not await invitations.start(context):
        return False
    context.changed("customers")
    await context.later("customers.win-back", outlet=str(context.outlet_id))
    return True


async def ask_each_week(context: Context, today: date) -> None:
    """The look of the night also thinks of guests, unless the owner has enough to read."""
    last = await invitations.last_run(context)
    if last and today - last.started_at.date() < timedelta(days=EVERY_DAYS):
        return
    if any(row.state == "waiting" for row in await invitations.every(context)):
        return
    if any(each.row.agreed for each in await missing(context, await here(context))):
        await ask(context)


@dataclass(frozen=True)
class Work:
    """Whom Kosh writes to, and what Gemini may read about them."""

    guests: dict[str, UUID]
    data: dict[str, Any]
    most_percent: int


async def prepare(context: Context, place: Here) -> Work:
    alone = await invitations.left_alone(context)
    chosen = [each for each in await missing(context, place) if each.row.agreed and each.row.id not in alone][:MOST]
    dishes = [dish.name for dish in await menu.dishes(context)]
    guests = {f"G{number}": each.row.id for number, each in enumerate(chosen, 1)}
    until = place.day + timedelta(days=VALID_DAYS)
    most_percent = min(MOST_PERCENT, place.details.discount_limit)
    data = {
        "restaurant": place.details.name,
        "highest percent": most_percent,
        VALID: f"{until.day} {until:%B}",
        "what came of older messages": _past(await invitations.every(context)) or "none sent yet",
        "guests": {key: await _guest(context, place, each, dishes) for key, each in zip(guests, chosen, strict=True)},
    }
    return Work(guests, data, most_percent)


async def compose(database: Database, restaurant: UUID, work: Work) -> list[Written]:
    good, mistakes = checked(
        await ai.ask(database, restaurant, WRITE, work.data), work.guests, work.data, work.most_percent
    )
    if mistakes:
        # Once more, only for those, with what was wrong.
        guests = {key: work.data["guests"][key] for key in mistakes}
        data = work.data | {"guests": guests, "mistakes in your last answer": mistakes}
        try:
            better, _ = checked(await ai.ask(database, restaurant, WRITE, data), work.guests, data, work.most_percent)
        except ai.NoAnswer:
            better = {}
        good |= better
    return list(good.values())


@job("customers.win-back")
async def write(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    if restaurant is None:
        return
    outlet = UUID(details["outlet"])
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        place = await here(context)
        work = await prepare(context, place)
    written: list[Written] = []
    problem = (
        None if work.guests else "Nobody new is missing right now. Kosh writes only to guests who agreed to messages."
    )
    if work.guests:
        try:
            written = await compose(database, restaurant, work)
            problem = None if written else "Kosh did not find good words this time. Try again."
        except ai.NoAnswer as error:
            problem = error.detail
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        await invitations.add(context, written, place.day + timedelta(days=VALID_DAYS))
        await invitations.end(context, problem)
        context.changed("customers")
    await context.after_saving()
