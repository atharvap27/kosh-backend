"""Looks for ideas in the last four weeks of an outlet. With less than that there are none, because they would be guesses."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from uuid import UUID

import structlog
from pydantic import BaseModel, Field

from kosh import ai, kitchen, stock
from kosh.ai import ideas
from kosh.ai.ideas import Idea
from kosh.assistant.numbers import is_true_to
from kosh.billing import figures
from kosh.billing.figures import Period
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.words import amount_of, money
from kosh.counter import Here, here, store, team
from kosh.customers import AWAY_AFTER, people
from kosh.menu import editing
from kosh.stock import recipes

log = structlog.get_logger("kosh")
WEEKS = 4
DAYS = WEEKS * 7
MOST_OF_A_KIND = 2
# Smaller ones are not worth the owner's time. Paise a month.
WORTHWHILE = 30_000
# If Kosh cannot know what the food costs.
USUAL_FOOD_SHARE = 0.35
EVENING = (19, 24)
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


@dataclass(frozen=True)
class Look:
    context: Context
    place: Here
    period: Period
    # What food costs of each rupee sold, and whether that is known or only usual.
    food_share: float
    knows_food: bool


# ---------- dishes that go together
A_FEW, ENOUGH_BILLS = 8, 40
# One more guest in ten says yes when asked. Staff know this as a careful guess.
SAY_YES = 0.10


async def pairs(look: Look) -> list[Idea]:
    """A dish that guests like with another one, but that most forget to order."""
    context = look.context
    menu = {dish_id: dish for dish_id, dish, is_sold in await editing.every_dish(context, context.outlet_id) if is_sold}
    costs = {dish: recipes.cost_of(parts) for dish, parts in (await recipes.lines(context)).items()}
    bills = (await figures.sales(context, look.period))[context.outlet_id].bills
    found: list[Idea] = []
    for row in await figures.together(context, look.period):
        dish, other = menu.get(row.dish), menu.get(row.other)
        if dish is None or other is None:
            continue
        price, other_price = dish.price_at(context.outlet_id), other.price_at(context.outlet_id)
        if dish.category == other.category or other_price > price:
            continue
        rate, usual = row.both / row.with_dish, row.with_other / bills
        if row.with_dish < ENOUGH_BILLS or row.both < A_FEW or rate > 0.5 or rate < usual * 1.15:
            continue
        cost = costs.get(row.other)
        earns = other_price - (cost if cost is not None else round(other_price * look.food_share))
        more = round(row.with_dish * SAY_YES)
        facts = {
            "dish": dish.name, "other": other.name, "dishId": str(row.dish), "otherId": str(row.other), "both": row.both, "bills": row.with_dish,
            "rate": round(rate * 100), "usual": round(usual * 100), "earns": earns, "more": more, "knowsCost": cost is not None,
        }  # fmt: skip
        found.append(
            Idea(
                "pair", f"{row.dish}+{row.other}", facts, f"Offer {other.name} with {dish.name}",
                f"{row.both} of {row.with_dish} bills with {dish.name} had {other.name} too. On all bills it is {facts['usual']} of 100, so the two go together.",
                f"Guests who order {dish.name} like {other.name} with it, but most do not think of it. If your staff ask, some more will say yes.",
                more * earns,
            )
        )  # fmt: skip
    chosen: list[Idea] = []
    for idea in sorted(found, key=lambda idea: -idea.worth):
        if not {idea.facts["dishId"], idea.facts["otherId"]} & {each.facts[key] for each in chosen for key in ("dishId", "otherId")}:  # fmt: skip
            chosen.append(idea)
    return chosen


# ---------- food that is thrown away on the same weekday
async def buy_less(look: Look) -> list[Idea]:
    lost: defaultdict[tuple[UUID, int], dict[date, tuple[int, int]]] = defaultdict(dict)
    names: dict[UUID, tuple[str, str]] = {}
    for row in await stock.wasted(look.context, look.period.first):
        if row.day <= look.period.last:
            names[row.item_id] = (row.name, row.unit)
            quantity, cost = lost[row.item_id, row.day.weekday()].get(row.day, (0, 0))
            lost[row.item_id, row.day.weekday()][row.day] = (quantity + row.quantity, cost + row.cost)
    found = []
    for (item, weekday), days in lost.items():
        cost = sum(cost for _, cost in days.values())
        # In whole or half units, and never more than what was usually lost.
        less = sum(quantity for quantity, _ in days.values()) // WEEKS // 500 * 500
        if len(days) < WEEKS - 1 or not less:
            continue
        (name, unit), day = names[item], WEEKDAYS[weekday]
        all_days = [look.period.first + timedelta(days=ahead) for ahead in range(DAYS)]
        weeks = [[each.isoformat(), days.get(each, (0, 0))[0]] for each in all_days if each.weekday() == weekday]
        facts = {"item": name, "unit": unit, "itemId": str(item), "weekday": weekday, "less": less, "cost": cost, "weeks": weeks, "times": len(days)}  # fmt: skip
        found.append(
            Idea(
                "buy-less", f"{item}+{weekday}", facts, f"Buy {amount_of(less, unit)} less {name} for {day}s",
                f"{name} worth {money(cost)} was thrown away on the last {WEEKS} {day}s.",
                f"On {day}s you lose {name} nearly every week. With {amount_of(less, unit)} less on the order, most of it is not bought in the first place.",
                cost,
            )
        )  # fmt: skip
    return found


# ---------- an evening on which guests wait too long
MORE_TABLES = 2
WAITS_LONGER = 1.4


async def extra_captain(look: Look) -> list[Idea]:
    context, zone, period = look.context, look.place.zone, look.period
    waits = await kitchen.waits(context, period.first, period.last, zone, EVENING)
    evenings = await figures.on_days(context, period, zone, EVENING)
    by_weekday: list[list[tuple[int, int]]] = [[] for _ in WEEKDAYS]
    for day, wait in waits.items():
        by_weekday[day.weekday()].append(wait)
    known = [
        round(sum(tickets * minutes for tickets, minutes in own) / sum(tickets for tickets, _ in own)) if own else None
        for own in by_weekday
    ]
    minutes = [each or 0 for each in known]
    slowest = minutes.index(max(minutes))
    others = [each for weekday, each in enumerate(known) if weekday != slowest and each is not None]
    captains = [
        row for row in await team.members(context, look.place) if row.left_on is None and row.title == "Captain"
    ]
    nights = [bills for day, bills in evenings.items() if day.weekday() == slowest]
    if len(others) < 3 or len(by_weekday[slowest]) < WEEKS - 1 or not captains or not nights:
        return []
    usual = round(sum(others) / len(others))
    if minutes[slowest] < usual * WAITS_LONGER or minutes[slowest] < usual + 5:
        return []
    average = sum(total for _, total in nights) // max(1, sum(bills for bills, _ in nights))
    pay_a_day = await team.pay_a_day(context, [row.id for row in captains])
    worth = round(WEEKS * (MORE_TABLES * average * (1 - look.food_share) - (pay_a_day or 0)))
    name = WEEKDAYS[slowest]
    facts = {
        "weekday": slowest, "minutes": minutes[slowest], "usual": usual, "by_weekday": known, "average": average, "pay": pay_a_day,
        "tables": round(sum(bills for bills, _ in nights) / len(nights)), "sales": sum(total for _, total in nights) // len(nights),
        "foodShare": round(look.food_share * 100), "knowsFood": look.knows_food,
    }  # fmt: skip
    return [
        Idea(
            "extra-captain", str(slowest), facts, f"Add one captain on {name} evening",
            f"Tables wait {minutes[slowest]} minutes for their food on {name} evening. On other evenings it is {usual} minutes.",
            f"{name} evening is when your guests wait longest. One more captain takes orders sooner, so tables are free sooner for the next guests.",
            worth,
        )
    ]  # fmt: skip


# ---------- regulars who stopped coming
ENOUGH_PEOPLE = 10
COME_BACK = 0.10


async def invite_back(look: Look) -> list[Idea]:
    groups = await people.groups(look.context, look.place.zone, look.place.day)
    away = next(group.people for group in groups if group.id == "away")
    agreed = [person for person in away if person.agreed]
    spent, bills = sum(person.spent for person in agreed), sum(person.bills for person in agreed)
    if len(agreed) < ENOUGH_PEOPLE or not bills:
        return []
    average, back = spent // bills, round(len(agreed) * COME_BACK)
    likes: defaultdict[str, int] = defaultdict(int)
    for person in away:
        if person.likes:
            likes[person.likes] += 1
    favourites = sorted(likes.items(), key=lambda each: (-each[1], each[0]))[:4]
    facts = {"people": len(away), "agreed": len(agreed), "average": average, "back": back, "favourites": favourites, "restaurant": look.place.details.name}  # fmt: skip
    return [
        Idea(
            "invite-back", "away", facts, f"Invite back {len(agreed)} regulars",
            f"{len(away)} regulars have not come for {AWAY_AFTER} days or more. {len(agreed)} of them agreed to messages, and a bill of theirs was {money(average)}.",
            "They liked your food before, so a friendly message is often enough. It costs you far less than finding new guests.",
            back * average,
        )
    ]  # fmt: skip


# ---------- looking
KINDS = {"pair": pairs, "buy-less": buy_less, "extra-captain": extra_captain, "invite-back": invite_back}


async def find(context: Context, place: Here) -> list[Idea]:
    """Only new ones, the best of each kind."""
    last = place.opening_day - timedelta(days=1)
    period = Period([place.outlet], last - timedelta(days=DAYS - 1), last)
    if not await figures.has_any(context, [place.outlet], period.first + timedelta(days=1)):
        return []
    known = store.share(await store.food_cost(context, [place.outlet], period.first, last), place.outlet)
    look = Look(context, place, period, known if known is not None else USUAL_FOOD_SHARE, known is not None)
    not_now = await ideas.forget_old(context, place.opening_day)
    found: list[Idea] = []
    for kind_name, kind in KINDS.items():
        fresh = [idea for idea in await kind(look) if (idea.kind, idea.subject) not in not_now and idea.worth >= WORTHWHILE]  # fmt: skip
        have = sum(own == kind_name and state != "dismissed" for (own, _), state in not_now.items())
        found += sorted(fresh, key=lambda idea: -idea.worth)[: max(0, MOST_OF_A_KIND - have)]
    return found


class Words(BaseModel):
    reason: str = Field(
        description="Why the owner should look at this, one or two short sentences with the main numbers"
    )
    why: str = Field(description="What is behind it, two short sentences in plain words")


WORDS = ai.Task(
    name="ideas.words",
    instructions="""You are Kosh, the helper of a restaurant owner in India. You get an idea that Kosh found in the bills, with its facts \
and a first version of the words. Write the words better: friendly, plain English that a busy owner understands at once.
- Copy every number and amount exactly as it stands. Never calculate, and never write a number that is not there.
- Do not write numbers as words. Do not promise anything. Do not add reasons that you cannot know.""",
    answer=Words,
    seconds=30,
)


async def _worded(database: Database, restaurant: UUID, idea: Idea) -> Idea:
    """With Gemini's words if they are true, otherwise with our own."""
    data = {"idea": idea.title, "reason": idea.reason, "why": idea.why}
    try:
        words = await ai.ask(database, restaurant, WORDS, data)
    except ai.NoAnswer:
        return idea
    sources = [idea.title, idea.reason, idea.why]

    def better(own: str, text: str) -> str:
        return text.strip() if 0 < len(text.strip()) <= 400 and is_true_to(text, sources) else own

    return idea._replace(reason=better(idea.reason, words.reason), why=better(idea.why, words.why))


async def look(database: Database, restaurant: UUID, outlet: UUID) -> int:
    """How many new ideas there are. Gemini is asked between two transactions, because it may take long."""
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        found = await find(context, await here(context))
    worded = [await _worded(database, restaurant, idea) for idea in found]
    async with database.transaction(restaurant) as tx:
        context = Context(tx, restaurant=restaurant, outlet=outlet)
        await ideas.add(context, worded)
        await ideas.looked(context, (await here(context)).calendar_day)
        if worded:
            context.changed("ideas")
    await context.after_saving()
    return len(worded)


async def look_everywhere(database: Database) -> None:
    """For the clock. It looks often, because a free server is not awake every night, but at each outlet once a day."""
    async with database.transaction() as tx:
        rows = await tx.all("select * from ai.outlets_to_look_at()")
    for row in rows:
        try:
            await look(database, row.restaurant_id, row.outlet_id)
        except Exception as error:
            log.error("no ideas for an outlet", outlet=str(row.outlet_id), exc_info=error)
            async with database.transaction(row.restaurant_id) as tx:
                context = Context(tx, restaurant=row.restaurant_id, outlet=row.outlet_id)
                await ideas.looked(context, (await here(context)).calendar_day)
