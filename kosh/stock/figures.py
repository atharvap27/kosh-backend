"""What the food cost, and what was used beside what the recipes say."""

from collections.abc import Sequence
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import Row

from kosh.core.context import Context

# Food that left the store. What a count finds too much was not used after all.
_SPENT = "sum(case when quantity <= 0 then cost else -cost end) filter (where kind in ('use', 'cancelled', 'waste', 'count', 'adjust'))"


async def cost_by_day(
    context: Context, outlets: Sequence[UUID], first: date, last: date
) -> dict[tuple[UUID, date], int]:
    """What the food cost, by outlet and day."""
    rows = await context.tx.all(
        f"select outlet_id, business_day as day, coalesce({_SPENT}, 0)::bigint as cost from stock.entries"  # noqa: S608
        " where outlet_id = any(:outlets) and business_day between :first and :last group by 1, 2",
        outlets=list(outlets), first=first, last=last,
    )  # fmt: skip
    return {(row.outlet_id, row.day): row.cost for row in rows}


async def use(context: Context, first: date, last: date) -> Sequence[Row[Any]]:
    """`planned` is what the recipes say. `extra` is what went out besides: thrown away, or missing at a count."""
    return await context.tx.all(
        "select i.id, i.name, i.unit, -coalesce(sum(e.quantity) filter (where e.kind = 'use'), 0)::bigint as planned,"
        " -coalesce(sum(e.quantity) filter (where e.kind in ('cancelled', 'waste', 'count', 'adjust')), 0)::bigint as extra,"
        " coalesce(sum(case when e.quantity <= 0 then e.cost else -e.cost end) filter (where e.kind in ('cancelled', 'waste', 'count', 'adjust')), 0)::bigint as worth"
        " from stock.entries e join stock.items i on i.id = e.item_id"
        " where e.outlet_id = :outlet and e.business_day between :first and :last group by i.id"
        " having bool_or(e.kind not in ('opening', 'delivery', 'below-zero')) order by worth desc, i.name",
        outlet=context.outlet_id, first=first, last=last,
    )  # fmt: skip
