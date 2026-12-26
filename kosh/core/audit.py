"""Who did what. The database accepts new lines only, never a change."""

import json
from uuid import UUID, uuid7

from kosh.core.context import Context


async def note(
    context: Context,
    action: str,
    *,
    subject: UUID | None = None,
    before: dict[str, object] | None = None,
    after: dict[str, object] | None = None,
) -> None:
    """`action` is such as "device.removed". Never put a customer's name, a mobile number or a PIN in here."""
    await context.tx.run(
        "insert into core.audit_log"
        " (id, restaurant_id, outlet_id, user_id, person_id, device_id, action, subject_id, before, after)"
        " values (:id, :restaurant, :outlet, :user, :person, :device, :action, :subject,"
        " cast(:before as jsonb), cast(:after as jsonb))",
        id=uuid7(), restaurant=context.restaurant_id, outlet=context.outlet, user=context.user, person=context.person,
        device=context.device, action=action, subject=subject,
        before=None if before is None else json.dumps(before), after=None if after is None else json.dumps(after),
    )  # fmt: skip
