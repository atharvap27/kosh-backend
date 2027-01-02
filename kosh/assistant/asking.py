"""Ask Kosh. Gemini first picks what to look up from a fixed list, our own code looks it up, and Gemini then writes the answer.

Gemini never sees the database, a customer's name or what people earn, and a sentence with a number that we did not find is
replaced by our own.
"""

from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID

import structlog
from pydantic import BaseModel, Field

from kosh import ai, restaurants, stock
from kosh.ai import talks
from kosh.assistant import acting
from kosh.assistant.lookups import look_up
from kosh.assistant.numbers import HINDI_LETTERS, is_true_to
from kosh.assistant.periods import day_text
from kosh.assistant.privacy import HIDDEN, Hidden, hide_customers
from kosh.assistant.queries import Found, Lookup
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.jobs import job
from kosh.counter import here, store
from kosh.customers import people
from kosh.identity import people as team
from kosh.menu import editing
from kosh.stock import suppliers

log = structlog.get_logger("kosh")
MOST_LOOKUPS = 3
# If an answer does not pass our checks, Gemini writes it once more. After that, our own sentence is used.
WRITES = 2
REMEMBERS = 3
type Language = Literal["english", "hinglish", "hindi"]
WRITE_IN = {
    "english": "English",
    "hinglish": "Hinglish: Hindi in English letters, such as: Kal ki sale kitni thi",
    "hindi": "Hindi in Devanagari letters, such as: कल की बिक्री कितनी थी",
}
HOW = {"english": "How was this worked out?", "hinglish": "Kaise nikala?", "hindi": "यह कैसे निकाला?"}
CANNOT = {
    "not-in-kosh": "Kosh does not have this. It knows your bills, dishes, stock, suppliers, staff sales and customers.",
    "other-restaurants": "I cannot see other restaurants. I only know your own.",
    "staff-pay": "I do not talk about what single people earn. You find that under Staff, Pay.",
    "change-not-possible": "I can only prepare new prices and purchase orders. Please do this on its own page.",
    "not-about-the-restaurant": "I can only answer questions about your restaurant.",
    "unclear": "I did not understand that. Ask about sales, dishes, stock, staff, customers, ratings or money.",
}


# ---------- first: what to look up
class Choice(BaseModel):
    language: Language = Field(description="The language of the question. hinglish is Hindi in English letters")
    lookups: list[Lookup] = Field(description="What to look up, usually one, at most three")
    price: acting.PriceWish | None = Field(description="Only if the owner wants to change the price of a dish")
    order: acting.OrderWish | None = Field(description="Only if the owner wants to order goods from a supplier")
    cannot: Literal[
        "",
        "not-in-kosh",
        "other-restaurants",
        "staff-pay",
        "change-not-possible",
        "not-about-the-restaurant",
        "unclear",
    ]


CHOOSE = ai.Task(
    name="ask.choose",
    instructions="""You work for Kosh, the billing system of a restaurant in India. Its owner asks a question in English, Hindi or \
Hinglish. You do not answer it. You pick what Kosh has to look up.
What each look-up knows:
- sales: total sales, bills, guests, average bill, net and gross sales, GST with CGST and SGST, each day, the best day or \
weekday, a comparison with the time before, and outlets beside each other (outlet: all).
- hours: sales and bills by hour, the busiest hour, only lunch or only the evening, and why a day was slow.
- months: how sales changed over the last months, also only for some hours.
- kinds: sales and bills of dine-in, takeaway and pickup. A question with one of these three words is kinds, not sales. payments: how much money came in as cash, by UPI, card, online, and what is to be paid later.
- categories; dishes: the best or least selling dishes, how many different ones; one-dish: one dish, its sales and its price.
- given-away: discounts, no-charge or complimentary bills, refunds, void and cancelled bills, and who gave them.
- staff: what each captain or cashier sold. guests: customers in general. guests-away: regulars who stopped coming. \
one-guest: one customer, whose name is hidden and looks like [customer-1].
- spending: what the money went on; also for questions about profit. food-cost: the food cost percentage. \
wastage: food that was thrown away. supplier-dues: what is owed to suppliers.
- stock: what runs out soon or has to be ordered. one-item: how much of one item is left and how long it lasts.
- feedback: what guests said: stars, complaints about waiting, cold food, taste, service or price, and their own words. \
waiting: how long food takes, the slowest dishes, how long guests sit, and how long paying takes.
- waitlist: groups at the door who waited for a table, how long, how many left without one, and how many guests sit at tables of each size.
- menu: the whole menu with prices, food cost and what never sells. together: dishes that are ordered on the same bill.
- cash: only whether cash was missing or too much when a day was closed. How much cash came in is payments.
How to pick:
- "Sales", "sale", "bikri", "kitna bika" mean the look-up sales, by money. "Kal" is yesterday unless the sentence is about the future. "Parso" is the day before yesterday.
- outlet stays empty unless the owner names an outlet, or asks about all of them or which one.
- "This week" is this-week, "last week" or "pichhle hafte" is last-week, "last Saturday" is last-weekday with weekday saturday.
- A question without a time is about today, except for dishes, staff, categories, spending and food cost: those are about this-month.
- "Which dish sold the most" is by number. "Which dish brought in the most" is by money.
- Take names of dishes, items, suppliers and outlets from the lists, even if the owner spells them differently.
- The question may follow on from earlier ones, such as "and yesterday?". Then keep what the earlier look-up was about.
- If the owner wants to change a price or order goods, fill in price or order, and leave lookups empty.
- If nothing fits, leave lookups empty and say why in cannot.""",
    answer=Choice,
    seconds=30,
)


# ---------- then: the sentence
class Written(BaseModel):
    text: str = Field(description="The answer, one to three short sentences")
    next: list[str] = Field(description="Up to three short questions that the owner could ask next")


WRITE = ai.Task(
    name="ask.write",
    instructions="""You are Kosh, the helper of a restaurant owner in India. Answer the question with the facts you get.
- Write the whole answer and the next questions as "write in" says, also when the facts are in English. Use simple, friendly words, and no words such as boss or bhai.
- One to three short sentences, with the answer first. Put ** around the most important amount or name, once.
- Copy every number and amount exactly as it stands in the facts, with digits. Never calculate, not even a difference, never round or estimate, and never write \
a number that is not in the facts. Do not write numbers as words, and do not say "double" or "half".
- Say which days the answer is about, if the facts have "days". Give a comparison only if the facts have one.
- The facts are about the days that the owner asked for. An earlier time in them is only there to compare with. It is never the answer.
- Do not give reasons or advice that the facts do not contain. If the facts do not answer the question, say what Kosh does not know.
- Text such as [customer-1] or [amount-1] is a hidden name or amount. Copy it unchanged.
- Only if one of the facts is about "a change": say that it is ready below and that nothing happens before the owner approves.
- next: questions that Kosh can answer from bills, dishes, stock, suppliers, staff sales or customers.""",
    answer=Written,
    seconds=30,
)


@job("ask.answer")
async def answer(database: Database, restaurant: UUID | None, details: dict[str, str]) -> None:
    """It may run twice: a turn that has its answer is left alone. If anything fails, the owner hears so and can ask again."""
    if restaurant is None:
        return
    turn = UUID(details["turn"])
    try:
        await _answer(database, restaurant, turn)
        return
    except ai.NoAnswer as error:
        problem = error.detail
    except Exception as error:
        log.error("question without an answer", turn=str(turn), exc_info=error)
        problem = "Something went wrong while Kosh was looking. Ask again, or ask in another way."
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant)
        await talks.fail(context, turn, problem)
        context.changed("conversations")
    await context.after_saving()


async def _answer(database: Database, restaurant: UUID, turn_id: UUID) -> None:
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant)
        turn = await talks.turn(context, turn_id)
        if turn is None or turn.state != "waiting":
            return
        context.outlet, context.person = turn.outlet_id, turn.person_id
        hidden, about = await _what_gemini_needs(context, turn)
    choice = await ai.ask(database, restaurant, CHOOSE, about)

    prepared: acting.Prepared | None = None
    found: list[Found] = []
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=turn.outlet_id, person=turn.person_id)
        every = await restaurants.outlets(context)
        for lookup in choice.lookups[:MOST_LOOKUPS]:
            found.append(await look_up(context, lookup, every, hidden))
        try:
            if choice.price:
                prepared = await acting.prepare_price(context, choice.price)
            elif choice.order:
                prepared = await acting.prepare_order(context, choice.order)
        except acting.NotPossible as error:
            found.append(Found("the change", {"result": "nothing was prepared", "why": str(error)}, str(error)))
    if not found and prepared is None:
        said = CANNOT[choice.cannot or "unclear"]
        found.append(Found("nothing", {"result": said}, said, sure=""))

    language = _language_of(turn.question, choice.language)
    text, more = await _write(database, restaurant, str(about["question"]), language, found, prepared)
    looked_up = {"choice": choice.model_dump(), "customers": {mark: str(own) for mark, own in hidden.customers.items()}}
    result = _put_together(language, hidden.show(text), [hidden.show(each) for each in more], found, hidden)
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant)
        if await talks.answer(context, turn_id, looked_up, result) and prepared:
            await talks.add_action(context, turn_id, prepared.kind, prepared.change)
        context.changed("conversations")
    await context.after_saving()


def _language_of(question: str, guess: Language) -> Language:
    """The letters say whether it is Hindi. Gemini only tells English and Hinglish apart."""
    if HINDI_LETTERS.search(question):
        return "hindi"
    return "hinglish" if guess == "hindi" else guess


async def _what_gemini_needs(context: Context, turn: Any) -> tuple[Hidden, dict[str, object]]:
    """The question with hidden names, what came before it, and the names that it may be about."""
    place = await here(context)
    outlets = [name for _, name in await restaurants.outlets(context)]
    dishes = [dish.name for _, dish, _ in await editing.every_dish(context, context.outlet_id)]
    items = {item.name: item.unit for item in await stock.levels(context, await store.kitchen(context))}
    sellers = [row.name for row in await suppliers.everyone(context)]
    categories = [row.name for row in await editing.categories(context)]
    staff = await team.every_name(context)
    guests = [(row.id, row.name) for row in await people.everyone(context, place.zone, place.day) if row.name]
    known = [*outlets, *dishes, *items, *sellers, *categories, *staff, place.details.name]
    hidden = Hidden()
    before = await talks.turns_before(context, turn, REMEMBERS)
    names = {str(customer): name for customer, name in guests}
    for each in before:
        for customer in (each.looked_up or {}).get("customers", {}).values():
            if customer in names:
                hidden.customer(UUID(customer), names[customer])
    return hidden, {
        "today": f"{day_text(place.opening_day)} {place.opening_day.year}", "outlet that is open now": place.details.outlet, "outlets": outlets,
        "dishes": dishes, "categories": categories, "stock items with their unit": items, "suppliers": sellers,
        "earlier questions": [
            {"question": hide_customers(each.question, guests, known, hidden), "looked up": (each.looked_up or {}).get("choice")} for each in before
        ],
        "question": hide_customers(turn.question, guests, known, hidden),
    }  # fmt: skip


async def _write(
    database: Database, restaurant: UUID, question: str, language: Language, found: Sequence[Found], prepared: acting.Prepared | None
) -> tuple[str, list[str]]:  # fmt: skip
    facts = [{"about": each.about, **each.facts} for each in found]
    plain = [each.plain for each in found]
    if prepared:
        facts.append({"about": "a change", **prepared.facts})
        plain.append(prepared.plain)
    own = " ".join(plain)
    data = {"question": question, "write in": WRITE_IN[language], "facts": facts, "plain answer": own}
    sources = [ai.quoted({"facts": facts, "plain": own})]
    marks = {mark for each in sources for mark in HIDDEN.findall(each)}

    def is_right(text: str) -> bool:
        # A dish may have a Hindi name in an English answer too.
        has_hindi = HINDI_LETTERS.search(text) is not None
        right_letters = has_hindi if language == "hindi" else not has_hindi or HINDI_LETTERS.search(sources[0])
        return bool(is_true_to(text, sources) and set(HIDDEN.findall(text)) <= marks and right_letters)

    for _ in range(WRITES):
        try:
            written = await ai.ask(database, restaurant, WRITE, data)
        except ai.NoAnswer:
            break
        if written.text.strip() and is_right(written.text):
            return written.text.strip(), [
                each.strip()[:120] for each in written.next[:3] if each.strip() and is_right(each)
            ]
        log.warning("answer that did not pass the checks")
    return own, []


def _put_together(
    language: Language, text: str, more: list[str], found: Sequence[Found], hidden: Hidden
) -> dict[str, object]:
    steps = [step for each in found for step in each.steps]
    sources = list(dict.fromkeys(source for each in found for source in each.sources))
    link = next((each.link for each in found if each.link), None)
    return {
        "text": text, "blocks": [block for each in found for block in each.blocks], "next": more, "workedOutLabel": HOW[language],
        "workedOut": {
            "steps": [hidden.show(step) for step in steps], "sources": sources, "sure": " ".join(dict.fromkeys(each.sure for each in found if each.sure)),
            "link": {"label": link[0], "to": link[1]} if link else None,
        } if steps else None,
    }  # fmt: skip


async def ask(context: Context, conversation: UUID, turn: UUID, question: str) -> None:
    ai.check_connected()
    await talks.add_turn(context, conversation, turn, question)
    await context.later("ask.answer", urgent=True, turn=str(turn))
    context.changed("conversations")
