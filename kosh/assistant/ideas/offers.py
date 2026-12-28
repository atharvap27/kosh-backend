"""Offers for posts: a quiet lunch, a festival, or a good dish that few people know. Found by our own code from four weeks of bills."""

from collections import defaultdict
from datetime import date, timedelta
from uuid import UUID

from kosh.assistant.ideas.finding import WEEKDAYS, WEEKS, Look
from kosh.billing import figures
from kosh.core.words import estimate, money
from kosh.menu import editing
from kosh.menu.editing import Dish
from kosh.promote.suggested import Offer
from kosh.stock import recipes

LUNCH = (12, 15)
# A weekday is quiet if its lunch brings less than this part of the others.
QUIET = 0.7
# The part of the gap that an offer may close.
CLOSES = 0.25
# In percent, and far below what the owner would be asked about twice.
LUNCH_CUT, FESTIVAL_CUT = 15, 10
SOON = timedelta(days=10)
# The same date each year.
FIXED = {(2, 14): "Valentine's Day", (3, 8): "Women's Day", (12, 25): "Christmas", (12, 31): "New Year's Eve"}
# These move with the moon. Only days on which all calendars agree. New ones have to be added each year.
MOVING = {
    date(2027, 8, 17): "Raksha Bandhan", date(2027, 9, 4): "Ganesh Chaturthi", date(2027, 10, 9): "Dussehra", date(2027, 10, 29): "Diwali",
}  # fmt: skip
WELL_KNOWN, GOOD_MARGIN, FEW_PLATES = 10, 0.65, 0.4


def festival_soon(today: date) -> tuple[date, str] | None:
    for ahead in range(SOON.days + 1):
        day = today + timedelta(days=ahead)
        name = MOVING.get(day) or FIXED.get((day.month, day.day))
        if name:
            return day, name
    return None


def nice_price(price: int, cut: int) -> int:
    """Less by so many percent, in rupees that end with 9 unless that would be far less."""
    rupees = price * (100 - cut) // 100 // 100
    nice = rupees // 10 * 10 - 1
    return (nice if nice >= rupees * 0.9 else rupees) * 100


def _roughly(amount: int) -> str:
    """An average in whole rupees."""
    return money(round(amount / 100) * 100)


async def find(look: Look, refused: set[tuple[str, str]]) -> list[Offer]:
    """At most one of each kind."""
    context = look.context
    menu = [
        (dish_id, dish) for dish_id, dish, is_sold in await editing.every_dish(context, context.outlet_id) if is_sold
    ]
    prices = {dish_id: dish.price_at(context.outlet_id) for dish_id, dish in menu}
    costs = {dish_id: recipes.cost_of(parts) for dish_id, parts in (await recipes.lines(context)).items()}
    sold = {row.name: row.quantity for row in await figures.dishes(context, look.period)}
    # Something to eat, not a drink or a bread: at least as dear as the middle of the menu.
    middle = sorted(prices.values())[len(prices) // 2] if prices else 0
    meals = sorted(((dish_id, dish) for dish_id, dish in menu if prices[dish_id] >= middle and sold.get(dish.name)), key=lambda each: -sold[each[1].name])  # fmt: skip

    def pays(dishes: list[UUID], price: int) -> bool:
        return sum(costs.get(dish, round(prices[dish] * look.food_share)) for dish in dishes) < price

    found = [_festival(look, meals, prices), *await _quiet_lunch(look, meals, prices), *_hidden_dishes(menu, prices, costs, sold)]  # fmt: skip
    chosen: dict[str, Offer] = {}
    for offer, dishes, price in filter(None, found):
        if (offer.kind, offer.subject) not in refused and pays(dishes, price):
            chosen.setdefault(offer.kind, offer)
    return list(chosen.values())


type Meals = list[tuple[UUID, Dish]]
# With the dishes in it, and its price.
type Candidate = tuple[Offer, list[UUID], int]


def _festival(look: Look, meals: Meals, prices: dict[UUID, int]) -> Candidate | None:
    soon = festival_soon(look.place.calendar_day)
    if soon is None or len(meals) < 2:
        return None
    (day, name), ((first, one), (second, two)) = soon, meals[:2]
    price = nice_price(prices[first] + prices[second], FESTIVAL_CUT)
    when = f"{day.day} {day:%B}"
    offer = f"{name}: {one.name} and {two.name} at {money(price)}, {when} from 7 pm"
    reason = f"{name} is on {day:%A} {when}. {one.name} and {two.name} are what your guests order most, together {money(prices[first] + prices[second])} on other days."  # fmt: skip
    title = f"{name} dinner at {money(price)}"
    return (Offer("festival", f"{name} {day.year}", offer[:120], title, reason, "", 0, day), [first, second], price)


async def _quiet_lunch(look: Look, meals: Meals, prices: dict[UUID, int]) -> list[Candidate]:
    by_day = await figures.by_hour_of_day(look.context, look.period, look.place.zone, LUNCH)
    weekdays: defaultdict[int, int] = defaultdict(int)
    for day, amount in by_day.items():
        weekdays[day.weekday()] += amount
    usual = {weekday: amount // WEEKS for weekday, amount in weekdays.items()}
    if len(usual) < 5 or not meals:
        return []
    found: list[Candidate] = []
    for weekday, amount in sorted(usual.items(), key=lambda each: each[1]):
        others = [each for own, each in usual.items() if own != weekday]
        average = sum(others) // len(others)
        if amount > average * QUIET:
            break
        dish_id, dish = meals[weekday % min(len(meals), 3)]
        price, day_name = nice_price(prices[dish_id], LUNCH_CUT), WEEKDAYS[weekday]
        more = estimate((average - amount) * CLOSES * WEEKS)
        found.append((
            Offer(
                "quiet-day", str(weekday), f"{dish.name} at {money(price)}, every {day_name}, 12 to 3 pm", f"{day_name} lunch: {dish.name} at {money(price)}",
                f"On {day_name}s, lunch brings in {_roughly(amount)}. On other days it is {_roughly(average)}.", f"About {money(more)} a month expected" if more else "", more,
            ),
            [dish_id], price,
        ))  # fmt: skip
    return found


def _hidden_dishes(
    menu: Meals, prices: dict[UUID, int], costs: dict[UUID, int], sold: dict[str, int]
) -> list[Candidate]:
    """Dishes that earn well but that few people order. Only with a recipe, because the margin has to be true."""
    plates = sorted((sold.get(dish.name, 0) for _, dish in menu), reverse=True)
    if len(plates) < WELL_KNOWN:
        return []
    few = plates[len(plates) // 2] * FEW_PLATES
    found: list[Candidate] = []
    for dish_id, dish in menu:
        price, cost, own = prices[dish_id], costs.get(dish_id), sold.get(dish.name, 0)
        if not cost or not price or 1 - cost / price < GOOD_MARGIN or own > few:
            continue
        times = f"{own} times" if own != 1 else "once"
        reason = f"You keep {money(price - cost)} of {money(price)} on each plate after food, but it was sold only {times} in {WEEKS} weeks."
        earns = f"{money(price - cost)} left from each plate"
        found.append((Offer("dish", str(dish_id), f"Have you tried our {dish.name}? {money(price)}, all week"[:120], f"Tell people about {dish.name}", reason, earns, price - cost), [dish_id], price))  # fmt: skip
    return sorted(found, key=lambda each: -each[0].worth)
