"""Kosh writes to customers who stopped coming: to each about their own habits, never one text for all. The owner sends them."""

import json
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID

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
VALID_DAYS = 14
MOST_PERCENT = 20
LONGEST_MESSAGE, LONGEST_REASON = 600, 300
NAME, UNTIL = "{name}", "{until}"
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
        "average bill in rupees": round(people.average(row) / 100), "usually has": likes or "not known",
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
- Start with a greeting and {NAME}, which Kosh replaces with the name. If there is a present, say the percent and "until {UNTIL}", which Kosh \
replaces with the date. A message without a present never has {UNTIL}.
- 2 to 4 short sentences, simple warm English like a real owner writes, at most one emoji. End with the name of the restaurant.
- Never say how often they came, how long they were away in days, or what they spent: that feels like being watched. "It has been a while" is fine.
- In the reason, copy numbers exactly as they stand. Never write numbers as words. Name only dishes that you are given.""",
    answer=Messages,
    thinking="medium",
    seconds=60,
)
_LINK = re.compile(r"(?i)https?:|www\.|\.com\b|\.in\b")


def checked(answer: Messages, guests: dict[str, UUID], data: dict[str, Any], most_percent: int) -> list[Written]:
    """Leaves out what the owner should not send."""
    good, seen = [], set[str]()
    for each in answer.messages:
        text, reason, customer = each.message.strip(), each.reason.strip(), guests.get(each.guest)
        facts = json.dumps(data["guests"].get(each.guest), ensure_ascii=False)
        percent = each.percent or None
        fits = (
            customer is not None
            and each.guest not in seen
            and text.count(NAME) == 1
            and (UNTIL in text) == (percent is not None)
            and (percent is None or (0 < percent <= most_percent and f"{percent}%" in text))
            and 0 < len(text) <= LONGEST_MESSAGE
            and 0 < len(reason) <= LONGEST_REASON
            and not any(pattern.search(text + reason) for pattern in (_LINK, HIDDEN))
            and is_true_to(text, [str(percent or "")])
            and is_true_to(reason, [facts, str(percent or "")])
            and "{" not in text.replace(NAME, "").replace(UNTIL, "")
        )
        if fits and customer:
            seen.add(each.guest)
            good.append(Written(customer, reason, percent, text))
    return good


def shown(row: Row[Any]) -> str:
    """The message as the guest reads it."""
    name = row.name.split()[0] if row.name != "Guest" else "there"
    text: str = row.message
    return text.replace(NAME, name).replace(UNTIL, f"{row.valid_until.day} {row.valid_until:%B}")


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


@job("customers.win-back")
async def write(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    if restaurant is None:
        return
    outlet = UUID(details["outlet"])
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        place = await here(context)
        alone = await invitations.left_alone(context)
        chosen = [each for each in await missing(context, place) if each.row.agreed and each.row.id not in alone][:MOST]
        dishes = [dish.name for dish in await menu.dishes(context)]
        guests = {f"G{number}": each.row.id for number, each in enumerate(chosen, 1)}
        most_percent = min(MOST_PERCENT, place.details.discount_limit)
        data = {
            "restaurant": place.details.name, "highest percent": most_percent, "what came of older messages": _past(await invitations.every(context)) or "none sent yet",
            "guests": {key: await _guest(context, place, each, dishes) for key, each in zip(guests, chosen, strict=True)},
        }  # fmt: skip
    written: list[Written] = []
    problem = None if chosen else "Nobody new is missing right now. Kosh writes only to guests who agreed to messages."
    if chosen:
        try:
            written = checked(await ai.ask(database, restaurant, WRITE, data), guests, data, most_percent)
            problem = None if written else "Kosh did not find good words this time. Try again."
        except ai.NoAnswer as error:
            problem = error.detail
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        await invitations.add(context, written, place.day + timedelta(days=VALID_DAYS))
        await invitations.end(context, problem)
        context.changed("customers")
    await context.after_saving()
