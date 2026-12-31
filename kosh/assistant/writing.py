"""Gemini writes the words of a post in English and Hindi. The owner reads and changes them before anyone gets them."""

import re
from collections.abc import Mapping, Sequence
from uuid import UUID

import structlog
from pydantic import BaseModel, Field

from kosh import ai
from kosh.assistant.numbers import is_true_to
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import job
from kosh.counter import here
from kosh.promote import suggested

log = structlog.get_logger("kosh")
LONGEST_HEADLINE, LONGEST_LINES, LONGEST_CAPTION = 40, 80, 1000
FREE = re.compile(r"(?i)\b(free|muft|complimentary|discount|off)\b|मुफ़्त|मुफ्त|फ्री|छूट|डिस्काउंट")
# Gemini writes this mark, and our own server puts the restaurant's number there.
PHONE = "[phone]"


class PostWords(BaseModel):
    headline: str = Field(description="For the poster, at most 40 letters")
    lines: str = Field(description="Under the headline: price, day and time, at most two short lines")
    headline_hindi: str = Field(description="The headline in Hindi, in Devanagari letters, at most 40 letters")
    lines_hindi: str = Field(description="The lines in Hindi, in Devanagari letters")
    caption: str = Field(description="Two to four friendly sentences in English")
    caption_hindi: str = Field(description="The same in natural Hindi, in Devanagari letters")


WRITE = ai.Task(
    name="post.words",
    instructions="""You write posts for a restaurant in India. The owner tells you the offer, and you write a poster and a caption that make \
people hungry.
- Say exactly the offer: the same dish, price, days and times. Never add a price, a discount, something free, a time or a dish.
- Write amounts and times with digits, as they stand in the offer. Do not write numbers as words.
- Warm and simple, like a neighbour who cooks well. No hashtags, no emojis, no words in capital letters. Every sentence starts with a capital letter.
- If a phone is given, end the caption with a sentence to call, and write the phone exactly as given.
- The Hindi must sound natural, not like a translation. Keep the names of dishes as Indians say them.""",
    answer=PostWords,
    seconds=40,
)


LIMITS = {"headline": LONGEST_HEADLINE, "headline_hindi": LONGEST_HEADLINE, "lines": LONGEST_LINES, "lines_hindi": LONGEST_LINES}  # fmt: skip


def mistakes_in(texts: Mapping[str, str], offer: str, others: Sequence[str], *, has_phone: bool) -> list[str]:
    """What is wrong, in words for Gemini: too long, or a promise that is not in the offer."""
    wrong = []
    for name, text in texts.items():
        longest = LIMITS.get(name, LONGEST_CAPTION)
        rules = {
            "is empty": bool(text),
            f"is longer than {longest} letters": len(text) <= longest,
            "has a number, or a number in words, that is not in the offer": is_true_to(text, [offer, *others]),
            "promises something free or a discount that is not in the offer": not FREE.search(text) or bool(FREE.search(offer)),
            "has [phone], but this restaurant has no phone": PHONE not in text or has_phone,
            "starts with a small letter": not text[:1].islower(),
        }  # fmt: skip
        wrong += [f"{name} {rule}" for rule, is_kept in rules.items() if not is_kept]
    return wrong


def checked(words: PostWords, offer: str, others: list[str], *, has_phone: bool = False) -> dict[str, str] | None:
    """None if Gemini promised something that is not in the offer."""
    texts = {name: text.strip() for name, text in words.model_dump().items()}
    return None if mistakes_in(texts, offer, others, has_phone=has_phone) else texts


async def ask(context: Context, wording: UUID, offer: str) -> None:
    ai.check_connected()
    await suggested.ask_for_words(context, wording, offer)
    await context.later("post.write", urgent=True, wording=str(wording))


@job("post.write")
async def write(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    """It may run twice: words that are written stay."""
    if restaurant is None:
        return
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant)
        row = await suggested.wording(context, UUID(details["wording"]))
        if row.state != "waiting":
            return
        context.outlet = row.outlet_id
        place = (await here(context)).details
    data = {"offer": row.offer, "restaurant": place.name, "outlet": place.outlet}
    try:
        words = await ai.ask(database, restaurant, WRITE, data | ({"phone": PHONE} if place.phone else {}))
        good = checked(words, row.offer, [place.name, place.outlet], has_phone=bool(place.phone))
        if good is None:
            log.warning("post with something that is not in the offer")
        texts = good and {name: text.replace(PHONE, place.phone) for name, text in good.items()}
    except ai.NoAnswer:
        texts = None
    async with database.transaction(restaurant) as tx:
        await suggested.finish_words(Context(tx, restaurant=restaurant), row.id, texts)
