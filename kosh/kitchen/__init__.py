"""The kitchen. Phase 1 only has its stations."""

from uuid import uuid7

from kosh.core.context import Context

USUAL_STATIONS = ["Tandoor", "Curry & fry", "Rice", "Drinks & sweets"]


async def add_usual_stations(context: Context) -> None:
    await context.tx.run_each(
        "insert into kitchen.stations (id, restaurant_id, name, position) values (:id, :restaurant, :name, :position)",
        [
            {"id": uuid7(), "restaurant": context.restaurant_id, "name": name, "position": position}
            for position, name in enumerate(USUAL_STATIONS)
        ],
    )
