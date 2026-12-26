"""What other companies' servers tell us. They repeat themselves, so each message counts once."""

from kosh.core.context import Context


async def is_new(context: Context, provider: str, event: str, kind: str) -> bool:
    count = await context.tx.run(
        "insert into core.webhook_inbox (provider, event_id, restaurant_id, kind) values (:provider, :event, :restaurant, :kind)"
        " on conflict do nothing",
        provider=provider, event=event, restaurant=context.restaurant_id, kind=kind,
    )  # fmt: skip
    return count > 0
