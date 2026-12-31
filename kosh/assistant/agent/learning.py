"""What came of each idea becomes a lesson, so that Kosh gets better for this one restaurant. Our own code writes it, from measured figures."""

from datetime import timedelta
from typing import Any

from sqlalchemy import Row

from kosh import restaurants
from kosh.ai import ideas, lessons
from kosh.assistant.ideas import showing
from kosh.core.context import Context
from kosh.core.words import money
from kosh.counter import Here

# So long after an approval nothing changes any more.
UNTIL_KNOWN = timedelta(days=60)


async def learn(context: Context, place: Here) -> int:
    """Measures every idea that the owner approved here. Returns from how many of them Kosh could tell something."""
    outlets = [outlet for outlet, _ in await restaurants.outlets(context)]
    learned = 0
    for row in await ideas.of_outlet(context):
        if row.state != "approved" or place.opening_day - row.decided_on > UNTIL_KNOWN:
            continue
        result = await showing.result_of(context, row, place, outlets)
        lesson = _lesson(row, result)
        if lesson:
            await lessons.learn(context, lesson[0], lesson[1], row.id)
            learned += 1
    return learned


def _lesson(row: Row[Any], result: showing.Result) -> tuple[lessons.Kind, str] | None:
    if result.verdict == "too-early":
        return None
    seen = result.measured
    if seen is None:
        how = f"It brought in {money(result.actual or 0)} a month, and {money(row.worth)} was expected."
    else:
        how = f"{seen.label}: {seen.before_text} before, {seen.after_text} after."
    match result.verdict:
        case "better" | "as-expected":
            return "worked", f"“{row.title}” worked. {how}"
        case "same":
            return "no-change", f"“{row.title}” changed nothing. {how}"
        case _:
            return "did-not-work", f"“{row.title}” did not work. {how}"
