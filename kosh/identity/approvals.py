"""A manager agrees to one action: this discount on this bill, or this dish cancelled. It counts once, for two minutes."""

from typing import Any, Literal
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh.core import audit, checks
from kosh.core.context import CheckedPin, Context
from kosh.core.problems import Problem, not_allowed
from kosh.identity import people, pins
from kosh.identity.pins import PinCheck

type Action = Literal[
    "discount",
    "cancel-dish",
    "lower-bill",
    "cancel-bill",
    "over-limit",
    "unpaid",
    "open-orders",
    "without-till",
    "close-day",
    "take-over",
]
WHY: dict[Action, str] = {
    "discount": "A discount above the limit needs a manager.",
    "cancel-dish": "The kitchen already has this dish. A manager has to agree.",
    "lower-bill": "The new bill is lower than the printed one. A manager has to agree.",
    "cancel-bill": "This bill was already printed. A manager has to agree.",
    "over-limit": "This customer would owe more than the limit. A manager has to agree.",
    "unpaid": "Marking a bill as unpaid needs a manager.",
    "open-orders": "Tables are still eating. A manager has to agree before the day closes.",
    "without-till": "Another till has not counted its cash. A manager has to agree before the day closes.",
    "close-day": "A manager has to agree that you close the day.",
    "take-over": "Another till worked on this bill and does not answer. A manager has to agree.",
}


# Everything else needs the right to void a bill.
RIGHT_FOR: dict[Action, str] = {"discount": "bill.discount", "close-day": "day.close"}


def _may_agree(action: Action, rights: dict[str, bool]) -> bool:
    if action == "discount":
        return rights.get("bill.discount") is False
    return RIGHT_FOR.get(action, "bill.void") in rights


class NeedsApproval(Problem):
    """The app asks who agrees, and then sends the same change again."""

    def __init__(self, action: Action, subject: UUID | None, amount: int) -> None:
        super().__init__(409, "needs-approval", WHY[action])
        self.more = {"action": action, "subject": str(subject) if subject else None, "amount": amount}


async def approvers(context: Context, action: Action) -> list[Row[Any]]:
    """Who may agree to this here."""
    here = await people.people_at(context, context.outlet_id, RIGHT_FOR.get(action, "bill.void"))
    may = [row for row in here if _may_agree(action, await people.rights_of(context, row.id))]
    return [*may, *await people.owners_with_pin(context)]


async def approve(
    context: Context, approver: UUID, pin: str, action: Action, subject: UUID | None, amount: int
) -> tuple[PinCheck, UUID | None]:
    """The caller must save the transaction also when the PIN is wrong."""
    if not _may_agree(action, await people.rights_of(context, approver)):
        raise not_allowed()
    check = await pins.check(context, approver, pin)
    if check.status != "ok":
        return check, None
    approval = uuid7()
    await context.tx.run(
        "insert into identity.approvals (id, restaurant_id, outlet_id, action, subject_id, amount, asked_by, approver_id, device_id)"
        " values (:id, :restaurant, :outlet, :action, :subject, :amount, :asked, :approver, :device)",
        id=approval, restaurant=context.restaurant_id, outlet=context.outlet, action=action, subject=subject, amount=amount,
        asked=context.person, approver=approver, device=context.device,
    )  # fmt: skip
    return check, approval


async def need(context: Context, action: Action, subject: UUID | None, amount: int = 0) -> UUID | None:
    """Uses up the approval that came with this request. Whoever may agree themselves needs none."""
    if context.sent:
        return await _agreed_at_till(context, action, subject, amount)
    if context.approval:
        used: UUID | None = await context.tx.value(
            "update identity.approvals set used_at = now() where id = :id and action = :action"
            " and subject_id is not distinct from :subject and amount >= :amount and device_id = :device and asked_by = :person"
            " and used_at is null and decided_at > now() - interval '2 minutes' returning id",
            id=context.approval, action=action, subject=subject, amount=amount, device=context.device, person=context.person,
        )  # fmt: skip
        if used:
            return used
    if context.person and _may_agree(action, await people.rights_of(context, context.person)):
        return None
    raise NeedsApproval(action, subject, amount)


async def _agreed_at_till(context: Context, action: Action, subject: UUID | None, amount: int) -> UUID | None:
    """It happened already. Without a manager's yes, the owner should look at it."""
    if context.approval:
        used: UUID | None = await context.tx.value(
            "update identity.approvals set used_at = core.at() where id = :id and action = :action and device_id = :device"
            " and amount >= :amount and used_at is null returning id",
            id=context.approval, action=action, device=context.device, amount=amount,
        )  # fmt: skip
        if used:
            return used
    # The till asked the server if it could, so the approval may be here already.
    for given in context.sent.approvals if context.sent else ():
        if given.action == action and given.amount >= amount and await _is_right(context, given, action):
            await context.tx.run(
                "insert into identity.approvals (id, restaurant_id, outlet_id, action, subject_id, amount, asked_by, approver_id,"
                " device_id, used_at, was_offline) values (:id, :restaurant, :outlet, :action, :subject, :amount, :asked, :approver,"
                " :device, core.at(), true) on conflict (id) do update set used_at = core.at()"
                " where approvals.device_id = excluded.device_id",
                id=given.id, restaurant=context.restaurant_id, outlet=context.outlet, action=action, subject=subject,
                amount=given.amount, asked=context.person or given.person, approver=given.person, device=context.device,
            )  # fmt: skip
            return given.id
    if context.person and _may_agree(action, await people.rights_of(context, context.person)):
        return None
    await checks.add(context, "not-allowed", subject or context.person or context.outlet_id, amount, action=action)
    return None


async def _is_right(context: Context, given: CheckedPin, action: Action) -> bool:
    is_typed = await pins.is_proof(context, given.person, given.proof, [str(given.id), action, str(given.amount)])
    return is_typed and _may_agree(action, await people.rights_of(context, given.person))


async def note(
    context: Context, action: str, subject: UUID, approval: UUID | None, *, amount: int, **after: object
) -> None:
    """A line in "Who did what", with the one who agreed."""
    await audit.note(context, action, subject=subject, approval=approval, amount=amount, after=after)
