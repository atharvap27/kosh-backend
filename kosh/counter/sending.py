"""Messages to guests and to the accountant. Until WhatsApp is connected they are only written down, and nobody may say "sent"."""

from datetime import date
from uuid import UUID, uuid7

from kosh import billing, messaging, orders
from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.counter import here
from kosh.counter.prints import money


async def ebill(context: Context, order: UUID, mobile: str) -> None:
    if not await orders.find(context, [order]):
        raise not_found("This bill")
    bill = await billing.current_bill(context, order)
    if bill is None or bill.state == "printed":
        raise refused("This bill is not paid yet.")
    text = f"{bill.seller_name}: bill {bill.number}, {money(bill.total)}. Thank you."
    await messaging.write_down(context, "e-bill", bill.id, mobile, text)


async def for_accountant(context: Context, first: date, last: date) -> None:
    details = (await here(context)).details
    if not details.accountant_mobile:
        raise refused("Add your accountant's number first, in Settings, Payments.")
    text = f"{details.name}: sales from {first:%d.%m.%Y} to {last:%d.%m.%Y} for your books."
    await messaging.write_down(context, "for-accountant", uuid7(), details.accountant_mobile, text)
    await audit.note(
        context, "export", after={"what": "Sales", "format": "whatsapp", "from": str(first), "to": str(last)}
    )
