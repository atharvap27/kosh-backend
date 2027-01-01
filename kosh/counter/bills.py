"""Bills at the counter and at the tables."""

from collections import Counter
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID, uuid5, uuid7

from sqlalchemy import Row

from kosh import billing, customers, floor, kitchen, menu, orders, payments
from kosh.billing import sums
from kosh.billing.states import place_of_supply
from kosh.core import checks
from kosh.core.context import Context, GivenNumber
from kosh.core.problems import Problem, not_found, refused
from kosh.counter import SERVICE_CHARGE, SERVICE_GST, Here, here, ingredients
from kosh.floor import visits
from kosh.identity import approvals, people
from kosh.kitchen import Cancelled, Sent
from kosh.orders import AddOn, Line, Order, Share, requests

COOKS_FOR = timedelta(minutes=12)
PICKUP_AFTER = timedelta(minutes=15)
HOUR = timedelta(hours=1)
OWN = "A till without a connection used its own number"
PAID_ELSEWHERE = "Another till was paid first"
TAKEN_OVER = "Another till took this bill over"
type When = Literal["now", "with-mains", "after-mains"]


@dataclass(frozen=True)
class Choice:
    code: int
    size: str | None = None
    add_ons: tuple[str, ...] = ()
    note: str = ""
    quantity: int = 1
    # What the app already shows: the line, and what one costs there. Only a till that saved it first is believed.
    line: UUID | None = None
    price: int | None = None
    gst_rate: int | None = None


@dataclass(frozen=True)
class Sending:
    """An order on its way to the kitchen. The app may have made the ID of the ticket, and joined sent dishes to other lines."""

    when: When = "now"
    kot: UUID | None = None
    # Each line, and the one that it ends up on. Lines of others that this app does not know yet stay where they are.
    onto: Mapping[UUID, UUID] | None = None


# ---------- sums
def totals_of(order: Order) -> sums.Totals:
    return sums.totals(
        [sums.Priced(line.unit_price, line.quantity, line.gst_rate) for line in order.lines],
        sums.Rules(order.rounding, order.service_charge, order.service_gst, order.points_for_rupee),
        discount_kind=order.discount_kind,
        discount_value=order.discount_value,
        points_used=order.points_used,
        online_charge=order.online_charge,
    )


def _content(order: Order) -> tuple[object, ...]:
    """Everything that a printed bill shows and that may still change."""
    dishes = Counter[tuple[object, ...]]()
    for line in order.lines:
        dishes[line.dish_id, line.size, line.add_ons, line.note, line.unit_price, line.gst_rate] += line.quantity
    off = order.discount_kind, order.discount_value, order.points_used, order.service_charge, order.online_charge
    return dishes, off, order.customer_id, order.company_gstin, order.company_name, order.company_address


# ---------- changing
@asynccontextmanager
async def changing(context: Context, order_id: UUID) -> AsyncIterator[Order]:
    """An open order, locked. A change to what its printed bill shows cancels that number and gives a new one."""
    order = await _lock(context, order_id)
    before = _content(order)
    yield order
    if _content(order) != before:
        paid = await _paid(context, order.id)
        if paid > totals_of(order).total:
            if not context.sent:
                raise refused(f"The guests already paid ₹{paid / 100:,.0f}. The bill cannot be lower than that.")
            await checks.add(context, "changed-twice", order.id, paid - totals_of(order).total, what="paid-more")
        order.nobody_asks()
        await _replace_paper(context, order)
    await orders.save(context, order)
    context.changed("bills")


async def _lock(context: Context, order_id: UUID, *, also_closed: bool = False) -> Order:
    """What a till adds to a bill that someone else closed meanwhile is on the bill for the rest."""
    rest = rest_of(order_id)
    if context.sent and any(order.state == "open" for order in await orders.find(context, [rest])):
        return await orders.lock(context, rest)
    return await orders.lock(context, order_id, also_closed=also_closed)


def rest_of(order_id: UUID) -> UUID:
    return uuid5(order_id, "rest")


async def start_rest(context: Context, order: Order, lines: Sequence[Line]) -> Order:
    """A second bill at the same place, for dishes that are not on the finished one. Someone should look at it."""
    outlet = await here(context)
    rest = replace(
        order, id=rest_of(order.id), state="open", lines=list(lines), closed_at=None, closed_by=None, close_reason=None,
        joined_into_id=None, points_used=0, online_charge=0, opened_at=context.at, device_id=context.device, asked_at=None,
        asked_by=None, asked_pay_by=None, asked_tip=0, held_at=None, held_by=None, hold_reason=None, _saved_lines={},
    )  # fmt: skip
    _share_discount(rest, None)
    await begin(context, outlet, rest)
    await checks.add(context, "changed-twice", rest.id, what="rest", bill=await _short_number(context, order.id))
    return rest


async def _short_number(context: Context, order_id: UUID) -> str:
    return (await billing.numbers_of(context, [order_id])).get(order_id, "")


async def _replace_paper(context: Context, order: Order) -> None:
    bill = await billing.current_bill(context, order.id)
    if bill is None:
        return
    outlet = await here(context)
    await billing.take_back(context, bill, "replaced", outlet.day, "The bill changed after printing")
    await billing.give_number(context, outlet.series(context.till), order.id)
    await billing.replaces(context, order.id, [bill.id])


# ---------- starting
async def rules_now(context: Context, outlet: Here) -> sums.Rules:
    """How the total of a new order is made. It keeps these, also if the owner changes the settings later."""
    loyalty = await customers.loyalty(context)
    return sums.Rules(outlet.rounding, 0, SERVICE_GST if outlet.charges_gst else 0, loyalty.points_for_rupee)


async def _start(
    context: Context, outlet: Here, order_id: UUID, kind: orders.Kind, *, table: UUID | None = None, guests: int = 0,
    captain: UUID | None = None, customer: UUID | None = None, lines: Sequence[Line] = (), token: str | None = None,
) -> Order:  # fmt: skip
    rules = await rules_now(context, outlet)
    order = Order(
        id=order_id, outlet_id=outlet.outlet, channel="counter" if context.till else "captain", kind=kind,
        business_day=outlet.day, rounding=rules.rounding, service_gst=rules.service_gst,
        points_for_rupee=rules.points_for_rupee, opened_at=outlet.at, opened_by=context.person, device_id=context.device,
        table_id=table, guests=guests, captain_id=captain, customer_id=customer, lines=list(lines),
        token=token or await orders.next_takeaway(context, outlet.outlet, outlet.day) if kind == "takeaway" else None,
    )  # fmt: skip
    return await begin(context, outlet, order, till=context.till)


async def begin(context: Context, outlet: Here, order: Order, *, till: UUID | None = None) -> Order:
    """Gets a number of the till, or one of the server for what guests and captains start."""
    await orders.add(context, order)
    await billing.give_number(context, outlet.series(till), order.id)
    context.changed("bills")
    return order


async def start(
    context: Context, order_id: UUID, kind: Literal["dine-in", "takeaway"], first: Choice | None, token: str | None = None
) -> None:  # fmt: skip
    """With its first dish, or empty when the customer is added first."""
    outlet = await here(context)
    lines = [await priced(context, outlet, first)] if first else []
    await _start(context, outlet, order_id, kind, lines=lines, token=token if context.sent else None)
    if context.till:
        await orders.show_tab(context, order_id)


async def seat(
    context: Context, order_id: UUID, table: str, guests: int, captain: UUID | None, customer: UUID | None
) -> None:
    place = await floor.table(context, context.outlet_id, table)
    await check_free(context, order_id, place)
    if not context.till:
        captain = context.person
    elif captain and captain not in {row.id for row in await people.people_at(context, context.outlet_id)}:
        raise not_found("This person")
    if customer:
        await customers.get(context, customer)
    await _start(
        context,
        await here(context),
        order_id,
        "dine-in",
        table=place,
        guests=guests,
        captain=captain,
        customer=customer,
    )


async def check_free(context: Context, order_id: UUID, place: UUID) -> None:
    """Two devices without a connection may both seat guests here. Then there are two bills, and a person joins them."""
    await orders.lock_tables(context, place)
    if not await orders.at_table(context, place):
        return
    if not context.sent:
        raise refused("This table is taken.")
    await checks.add(context, "changed-twice", order_id, what="table")


async def priced(context: Context, outlet: Here, choice: Choice, channel: menu.Channel | None = None) -> Line:
    """A dish at the price on the menu now. The app only says which dish it means."""
    dish = await menu.sold_dish(
        context, outlet.outlet, choice.code, outlet.zone, with_gst=outlet.charges_gst, channel=channel, when="ever" if context.sent else "now"
    )  # fmt: skip
    if dish is None:
        raise Problem(409, "dish-out", "This dish is not on the menu now.")
    if dish.out_since and not context.sent:
        raise Problem(409, "dish-out", f"{dish.name} is out of stock.")
    size = next((each for each in dish.sizes if each["name"] == choice.size), dish.sizes[0] if dish.sizes else None)
    add_ons = tuple(
        AddOn(each["name"], each["price"], each["hindi"]) for each in dish.add_ons if each["name"] in choice.add_ons
    )
    price = ((size["price"] if size else dish.price) or 0) + sum(each.price for each in add_ons)
    gst_rate = dish.gst
    if context.sent and choice.price is not None:
        # The guests were told the price that the till had. It may be from before the owner changed it, and nothing else.
        if choice.price != price and not await menu.price_changed(context, dish.id):
            await checks.add(
                context, "different-sum", choice.line or dish.id, price - choice.price, what="price", dish=dish.name
            )
        price, gst_rate = choice.price, dish.gst if choice.gst_rate is None else choice.gst_rate
    return Line(
        id=choice.line or uuid7(), dish_id=dish.id, code=dish.code, name=dish.name, name_hindi=dish.name_hindi, size=size["name"] if size else None,
        add_ons=add_ons, note=choice.note, quantity=choice.quantity, unit_price=price,
        gst_rate=gst_rate, hsn=dish.hsn, station=dish.station,
    )  # fmt: skip


# ---------- dishes
async def add_dish(context: Context, order_id: UUID, choice: Choice) -> None:
    if context.sent:
        order = await orders.lock(context, order_id, also_closed=True)
        if order.state != "open" and not await orders.find(context, [rest_of(order_id)]):
            await start_rest(context, order, [await priced(context, await here(context), choice)])
            return
    async with changing(context, order_id) as order:
        orders.place_line(order.lines, await priced(context, await here(context), choice), choice.line)


async def change_dish(context: Context, order_id: UUID, line: UUID, choice: Choice) -> None:
    async with changing(context, order_id) as order:
        orders.change_line(order, line, await priced(context, await here(context), choice))


async def set_quantity(
    context: Context, order_id: UUID, line: UUID, quantity: int, extra_on: UUID | None = None
) -> bool:
    """False if the bill has no table and is empty now: then it closes, as if it was never started."""
    async with changing(context, order_id) as order:
        orders.set_quantity(order, line, quantity, extra_on)
    if order.lines or order.table_id or await _paid(context, order.id):
        return True
    await close_unused(context, order, "No dishes left")
    return False


async def _paid(context: Context, order_id: UUID) -> int:
    return sum(row.counted for row in (await payments.of_orders(context, [order_id]))[order_id])


async def cancel_dish(
    context: Context, order_id: UUID, line_id: UUID, quantity: int, reason: str, was_wasted: bool | None, left: int | None = None
) -> None:  # fmt: skip
    """`left` is how many the app still shows, so that a dish which two devices cancelled counts once."""
    async with changing(context, order_id) as order:
        if context.sent and all(line.id != line_id for line in order.lines):
            return
        line = order.line(line_id)
        if not line.is_sent:
            raise refused("The kitchen does not have this dish yet. Remove it from the bill.")
        quantity = min(quantity, line.quantity if left is None else max(0, line.quantity - left))
        if quantity == 0:
            return
        amount = line.unit_price * quantity
        approval = await approvals.need(context, "cancel-dish", order_id, amount)
        before = totals_of(order).total
        await kitchen.cancel(
            context, order_id, line.dish_id, line.details, quantity, Cancelled(reason, was_wasted, approval)
        )
        orders.take_off(order, line, quantity)
        if was_wasted:
            await ingredients.cooked_for_nothing(context, line.dish_id, quantity)
        await approvals.note(
            context, "dish.cancelled", order_id, approval, amount=amount, dish=line.name, quantity=quantity, reason=reason,
            wasted=was_wasted, place=await long_place(context, order),
        )  # fmt: skip
    # One yes is enough: printing the new bill does not ask for it again.
    await billing.agree_off(context, order_id, before - totals_of(order).total)
    context.changed("kitchen")


# ---------- who pays, and how much less
@dataclass(frozen=True)
class Company:
    gstin: str = ""
    name: str = ""
    address: str = ""


async def set_customer(
    context: Context, order_id: UUID, customer: UUID | None, use_points: bool, company: Company
) -> None:
    async with changing(context, order_id) as order:
        order.customer_id, order.points_used = customer, 0
        order.company_gstin, order.company_name, order.company_address = company.gstin, company.name, company.address
        if customer:
            known, loyalty = await customers.get(context, customer), await customers.loyalty(context)
            if use_points:
                if not loyalty.is_on or known.points < max(loyalty.least_points, 1):
                    raise refused("This customer cannot use points yet.")
                without = totals_of(order)
                order.points_used = min(
                    known.points, (without.subtotal - without.discount) * order.points_for_rupee // 100
                )


async def set_discount(context: Context, order_id: UUID, kind: str | None, value: int, reason: str, limit: int) -> None:
    async with changing(context, order_id) as order:
        order.discount_kind = order.discount_value = order.discount_reason = None
        order.discount_by = order.discount_approval_id = None
        if not kind or value <= 0:
            return
        rights = await people.rights_of(context, context.person) if context.person else {}
        subtotal = totals_of(order).subtotal
        amount = sums.discount_amount(kind, value, subtotal)
        # Percent of paise, so nothing is rounded before it is compared.
        is_large = amount * 100 > subtotal * limit
        if "bill.discount" not in rights or is_large:
            order.discount_approval_id = await approvals.need(context, "discount", order_id, amount)
            await approvals.note(
                context, "discount.large", order_id, order.discount_approval_id, amount=amount, reason=reason
            )
        order.discount_kind, order.discount_value, order.discount_reason = kind, value, reason
        order.discount_by = context.person


async def set_service_charge(context: Context, order_id: UUID, percent: int, *, is_offered: bool) -> None:
    """Only when the guests ask for it, and only at a table."""
    async with changing(context, order_id) as order:
        if percent and (percent != SERVICE_CHARGE or not is_offered or order.kind != "dine-in"):
            raise refused("This restaurant does not take a service charge here.")
        order.service_charge = percent * 100


# ---------- where, and later
async def set_place(context: Context, order_id: UUID, table: str | None, guests: int, token: str | None = None) -> None:
    async with changing(context, order_id) as order:
        if order.table_id:
            raise refused("This bill already has a table. Move it instead.")
        if table is None:
            order.kind, order.guests, order.service_charge = "takeaway", 0, 0
            told = token if context.sent else None
            order.token = (
                order.token or told or await orders.next_takeaway(context, order.outlet_id, order.business_day)
            )
            return
        place = await floor.table(context, order.outlet_id, table)
        await check_free(context, order_id, place)
        order.kind, order.token, order.table_id, order.guests = "dine-in", None, place, guests


async def hold(context: Context, order_id: UUID, reason: str) -> None:
    async with changing(context, order_id) as order:
        order.held_at, order.held_by, order.hold_reason = (await here(context)).at, context.person, reason
    await orders.hide_tab(context, order_id)


async def resume(context: Context, order_id: UUID) -> None:
    async with changing(context, order_id) as order:
        order.held_at = order.held_by = order.hold_reason = None


async def _was_paid_meanwhile(context: Context, order_id: UUID) -> bool:
    """A request that came late. Nobody waits for that bill any more, so there is nothing to do or to tell."""
    return bool(context.sent) and (await _lock(context, order_id, also_closed=True)).state == "closed"


async def ask_for_bill(context: Context, order_id: UUID) -> None:
    if await _was_paid_meanwhile(context, order_id):
        return
    async with changing(context, order_id) as order:
        if order.unsent:
            raise refused("Send the new dishes to the kitchen first.")
        order.asked_at, order.asked_by = (await here(context)).at, context.person


async def stop_asking(context: Context, order_id: UUID) -> None:
    if await _was_paid_meanwhile(context, order_id):
        return
    async with changing(context, order_id) as order:
        order.nobody_asks()


async def take_over(context: Context, order_id: UUID) -> None:
    """The till that had this bill does not answer, so it goes on here. That till may still print its old number."""
    async with changing(context, order_id) as order:
        if order.till_id in (None, context.till):
            return
        approval = await approvals.need(context, "take-over", order_id)
        await approvals.note(context, "bill.taken-over", order_id, approval, amount=totals_of(order).total)
        if await billing.current_bill(context, order_id) is None:
            await billing.end_number(context, order_id, TAKEN_OVER, was_used=True)
            await billing.give_number(context, (await here(context)).series(None), order_id)


# ---------- ending without a sale
async def remove_empty(context: Context, order_id: UUID) -> None:
    order = await orders.lock(context, order_id)
    if order.lines:
        raise refused("This bill has dishes on it.")
    if await _paid(context, order_id):
        raise refused("Money has already been received on this bill.")
    await close_unused(context, order, "No dishes")


async def cancel(context: Context, order_id: UUID, reason: str) -> None:
    order = await orders.lock(context, order_id)
    if order.held_at is None:
        raise refused("Only bills on hold can be deleted.")
    if await _paid(context, order_id):
        raise refused("Money has already been received on this bill.")
    await close_unused(context, order, reason)


async def close_unused(context: Context, order: Order, reason: str) -> None:
    """A printed bill keeps its number and needs a manager. The kitchen hears that nobody wants the food."""
    outlet = await here(context)
    bill, before = await billing.current_bill(context, order.id), await billing.not_yet_replaced(context, order.id)
    was_sent, approval = await kitchen.was_sent(context, order.id), None
    total = bill.total if bill else await billing.total_of(context, before) or totals_of(order).total
    if bill or before:
        approval = await approvals.need(context, "cancel-bill", order.id, total)
    if bill:
        await billing.take_back(context, bill, "cancelled", outlet.day, reason, approval)
    await billing.no_new_bill(context, order.id, approval)
    if bill or before or was_sent:
        await approvals.note(context, "bill.cancelled", order.id, approval, amount=total, reason=reason)
    await billing.end_number(context, order.id, reason, was_used=was_sent)
    await kitchen.cancel_all(context, order.id, Cancelled(reason, None, approval))
    orders.close(context, order, "cancelled", outlet.at, reason)
    await orders.save(context, order)
    await orders.hide_tab(context, order.id)
    context.changed("bills", "kitchen")


# ---------- the kitchen
async def send(context: Context, order_id: UUID, sending: Sending = Sending()) -> int | None:
    """Sends the dishes that the kitchen does not have yet. The answer is the number of the KOT, or None."""
    async with changing(context, order_id) as order:
        return await send_lines(context, order, await here(context), sending)


async def send_lines(
    context: Context, order: Order, outlet: Here, sending: Sending = Sending(), *, only: Sequence[Line] | None = None
) -> int | None:  # fmt: skip
    """`only` are dishes that a guest ordered. What a captain is still typing for that table stays where it is."""
    if only is None and sending.onto is not None:
        only = [line for line in order.unsent if line.id in sending.onto]
    waiting = order.unsent if only is None else only
    if not waiting:
        return None
    ready_at = outlet.at + COOKS_FOR
    number = await kitchen.send(
        context, order.id,
        [Sent(line.dish_id, line.code, line.name, line.station, line.quantity, line.details) for line in waiting],
        day=outlet.day, kind=order.kind, place=await short_place(context, order), asked_by=await _asked_by(context, order),
        serve=None if sending.when == "now" else sending.when, promised_at=order.ready_at if order.kind == "pickup" else None,
        kot=sending.kot,
    )  # fmt: skip
    orders.mark_sent(order, waiting, ready_at, sending.onto)
    if order.kind != "dine-in" and (order.ready_at is None or order.ready_at < ready_at):
        order.ready_at = outlet.at + PICKUP_AFTER
    context.changed("kitchen")
    return number


async def _asked_by(context: Context, order: Order) -> str:
    """ "Pooja, 4 guests", or "Counter, Sunita" """
    person = order.captain_id or context.person
    name = (await people.names(context, [person])).get(person, "") if person else ""
    guests = f"{order.guests} guest{'' if order.guests == 1 else 's'}" if order.guests else ""
    return ", ".join(part for part in ("" if order.captain_id else "Counter", name.split(" ")[0], guests) if part)


async def short_place(context: Context, order: Order) -> str:
    """ "T7", the takeaway number, or the bill number of a bill without a table yet."""
    if order.table_id:
        return (await floor.names(context, [order.table_id]))[order.table_id]
    if order.token:
        return order.token
    number = await billing.number_of(context, order.id)
    return number.short if number else ""


async def long_place(context: Context, order: Order) -> str:
    short = await short_place(context, order)
    part = f", bill {order.part}" if order.part else ""
    if order.table_id:
        return f"Table {short.removeprefix('T')}{part}"
    if order.token:
        return f"{'Takeaway' if order.kind == 'takeaway' else 'Pickup'} {short}{part}"
    return ""


# ---------- several bills
async def move(context: Context, from_table: str, to_table: str) -> None:
    old, new = [await floor.table(context, context.outlet_id, name) for name in (from_table, to_table)]
    await orders.lock_tables(context, old, new)
    if old == new:
        raise refused("This table is taken.")
    for order in (await orders.at_table(context, old))[:1]:
        await check_free(context, order.id, new)
    for order in await orders.at_table(context, old, lock=True):
        order.table_id, order.moved_from_id = new, None if order.moved_from_id == new else old
        await kitchen.follow(context, order.id, to_table)
        await orders.save(context, order)
    await _phones_follow(context, old, new)
    context.changed("bills", "kitchen")


async def _phones_follow(context: Context, old: UUID, new: UUID) -> None:
    await visits.follow(context, old, new)
    await requests.follow(context, old, new)


async def merge(context: Context, order_id: UUID, into_id: UUID, onto: Mapping[UUID, UUID] | None = None) -> None:
    """Puts one bill onto another. Each payment stays with the bill that it was made for, so that comes first."""
    order, into = await orders.lock_both(context, order_id, into_id)
    if await _paid(context, order_id):
        raise refused("Money was already received on this bill. Take the rest first, then join the tables.")
    outlet, before = await here(context), _content(into)
    for line in order.lines:
        orders.place_line(into.lines, replace(line, id=uuid7()), (onto or {}).get(line.id))
    into.guests += order.guests
    into.customer_id = into.customer_id or order.customer_id
    into.online_charge += order.online_charge
    if _content(into) != before:
        into.nobody_asks()
        await _replace_paper(context, into)
    old = await billing.not_yet_replaced(context, order_id)
    bill = await billing.current_bill(context, order_id)
    reason = "Joined with another bill"
    if bill:
        await billing.take_back(context, bill, "replaced", outlet.day, reason)
        old.append(bill.id)
    # First the new place, so that no printed bill is left without one.
    await billing.replaces(context, into_id, old)
    await billing.no_new_bill(context, order_id, None)
    await billing.end_number(context, order_id, reason, was_used=await kitchen.was_sent(context, order_id))
    await kitchen.follow(context, order_id, await short_place(context, into), into_id)
    order.joined_into_id = into_id
    orders.close(context, order, "joined", outlet.at, reason)
    order.lines = []
    for each in (order, into):
        await orders.save(context, each)
    await orders.hide_tab(context, order_id)
    if (
        order.table_id
        and into.table_id not in (None, order.table_id)
        and not await orders.at_table(context, order.table_id)
    ):
        await _phones_follow(context, order.table_id, into.table_id)
    context.changed("bills", "kitchen")


async def split(
    context: Context, order_id: UUID, groups: Sequence[Sequence[Share]], ids: Sequence[UUID] = ()
) -> list[UUID]:
    """By dish. The first group stays on this bill. The new bills together take the place of a printed one."""
    if await _paid(context, order_id):
        raise refused("Money has already been received on this bill.")
    new_ids = [order_id]
    async with changing(context, order_id) as order:
        parts = orders.split_lines(order, groups)
        if len(parts) < 2:
            return new_ids
        names = orders.free_part_names(order, await orders.open_orders(context, order.outlet_id))
        if len(parts) > len(names):
            raise refused("A bill can be split into 8 at most.")
        discounts: list[int | None] = [order.discount_value] * len(parts)
        if order.discount_kind == "amount" and order.discount_value:
            sizes = [sum(line.unit_price * line.quantity for line in lines) for lines in parts]
            discounts = [share or None for share in sums.share_discount(order.discount_value, sizes)]
        original, outlet = replace(order), await here(context)
        order.lines, order.part = parts[0], names[0]
        _share_discount(order, discounts[0])
        others = []
        for index, (lines, name, discount) in enumerate(zip(parts[1:], names[1:], discounts[1:], strict=False)):
            other = replace(
                original, id=ids[index] if index < len(ids) else uuid7(), lines=lines, part=name, points_used=0, online_charge=0, device_id=context.device,
                asked_at=None, asked_by=None, asked_pay_by=None, asked_tip=0, _saved_lines={},
            )  # fmt: skip
            _share_discount(other, discount)
            others.append(other)
    # The old bill is cancelled by now, if it was printed.
    old = await billing.not_yet_replaced(context, order_id)
    await billing.save_parts(context, order_id, [])
    for other in others:
        await orders.add(context, other)
        await billing.give_number(context, outlet.series(context.till), other.id)
        await billing.replaces(context, other.id, old)
        await kitchen.share(context, order_id, other.id)
        if context.till:
            await orders.show_tab(context, other.id)
        new_ids.append(other.id)
    context.changed("kitchen")
    return new_ids


def _share_discount(order: Order, value: int | None) -> None:
    order.discount_value = value
    if value is None:
        order.discount_kind = order.discount_reason = order.discount_by = order.discount_approval_id = None


# ---------- the legal bill
async def _of_others(context: Context, order_id: UUID, old: billing.Replaced) -> int:
    """What the other new bills come to that take the place of the same printed ones."""
    others = {each: bill.total for each, bill in (await billing.current_bills(context, old.orders)).items()}
    open_ones = await orders.find(context, [each for each in old.orders if each not in others and each != order_id])
    return sum(others.values()) + sum(totals_of(each).total for each in open_ones if each.state == "open")


async def least_totals(context: Context, order_ids: Sequence[UUID]) -> dict[UUID, int]:
    """Below this, a manager has to agree before the bill is printed. A till must know it also when it is alone."""
    found = {}
    for order_id in await billing.replacing(context, order_ids):
        old = await billing.replaced_by(context, order_id)
        if old:
            found[order_id] = max(0, old.old_total - await _of_others(context, order_id, old))
    return found


async def check_lower_total(context: Context, order: Order) -> None:
    """If this order takes the place of a printed bill, all new ones together may only be lower if a manager agrees."""
    old = await billing.replaced_by(context, order.id)
    if old is None:
        return
    new_total = totals_of(order).total + await _of_others(context, order.id, old)
    approval = None
    if new_total < old.old_total:
        lower_by = old.old_total - new_total
        # Money that Razorpay has confirmed cannot wait for a manager, so the owner looks at it later.
        if context.person is None:
            await checks.add(context, "not-allowed", order.id, lower_by)
        else:
            approval = await approvals.need(context, "lower-bill", order.id, lower_by)
        await approvals.note(
            context, "bill.lower", order.id, approval, amount=lower_by, before=old.old_total, now=new_total
        )
    await billing.note_new_total(context, old.old_bills, new_total, approval)


def own_number(context: Context, order_id: UUID) -> GivenNumber | None:
    """The number that is on the till's paper."""
    return context.sent.numbers.get(order_id) if context.sent else None


async def header_of(context: Context, order: Order, outlet: Here) -> dict[str, object]:
    """Who sells, who buys and where, as it is now."""
    details, server = outlet.details, order.captain_id or context.person
    return {
        "title": "Bill of supply" if details.gst_on_food == "composition" or not outlet.charges_gst else "Tax invoice",
        "seller_name": ", ".join(part for part in (details.name, details.outlet) if part),
        "seller_legal_name": details.legal_name or details.name, "seller_address": details.address,
        "seller_phone": details.phone, "seller_gstin": details.gstin, "seller_fssai": details.fssai,
        "buyer_gstin": order.company_gstin, "buyer_name": order.company_name, "buyer_address": order.company_address,
        "place_of_supply": place_of_supply(details.gstin), "kind": order.kind, "place": await long_place(context, order),
        "guests": order.guests, "customer_id": order.customer_id,
        "served_by": (await people.names(context, [server])).get(server, "") if server else "",
    }  # fmt: skip


async def issue(context: Context, order: Order, outlet: Here, printed: sums.Totals | None = None) -> UUID:
    """The bill of this order as it is now. A number from before 1 April is changed for one of the new year.
    `printed` are the sums on the paper of a till, which count also if the server gets others."""
    await check_lower_total(context, order)
    number, series = await billing.number_of(context, order.id), outlet.series(context.till)
    own = own_number(context, order.id)
    if number and number.financial_year == series.year and (own is None or own.text == number.text):
        number_id = number.id
    else:
        why = (
            "A new financial year began" if own is None or number is None or own.year != number.financial_year else OWN
        )
        await billing.end_number(context, order.id, why, was_used=False)
        number_id = (await billing.give_number(context, series, order.id)).id
    totals = printed or totals_of(order)
    lines = [
        billing.BillLine(line.dish_id, line.code, line.name, line.name_hindi, line.details, line.quantity, line.unit_price, line.gst_rate, line.hsn)
        for line in order.lines
    ]  # fmt: skip
    return await billing.issue(
        context, order.id, number_id, outlet.calendar_day, await header_of(context, order, outlet), lines, totals,
        [
            billing.Adjustment("discount", totals.discount, order.discount_reason or "", order.discount_by, order.discount_approval_id),
            billing.Adjustment("points", totals.points),
            billing.Adjustment("service-charge", totals.service_charge),
            billing.Adjustment("online-charge", totals.online_charge),
        ],
    )  # fmt: skip


async def print_bill(context: Context, order_id: UUID, printed: sums.Totals | None = None) -> tuple[Row[Any], bool]:
    """The bill, and whether it was printed before. Printing again without a change says "Duplicate"."""
    order = await orders.lock(context, order_id, also_closed=True)
    bill, own = await billing.current_bill(context, order_id), own_number(context, order_id)
    if bill and own and own.text != bill.number and order.state == "open":
        # Two devices printed it. The paper of the till that comes later takes the place of the other.
        await _replace_paper(context, order)
        await checks.add(context, "changed-twice", order_id, bill.total, what="printed", bill=bill.short)
        bill = None
    elif bill and own and own.text != bill.number:
        total = printed.total if printed else bill.total
        await billing.cancelled_paper(
            context, (await here(context)).series(context.till), order_id, PAID_ELSEWHERE, total
        )
    if bill is None:
        if not order.lines:
            raise refused("This bill has no dishes yet.")
        await issue(context, order, await here(context), printed)
        bill = await billing.current_bill(context, order_id)
    if bill is None:
        raise RuntimeError("The bill was just made")
    is_duplicate = await billing.printed(context, bill.id)
    if is_duplicate:
        await approvals.note(context, "bill.printed-again", order_id, None, amount=bill.total)
    context.changed("bills")
    return bill, is_duplicate
