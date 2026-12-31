"""python -m evaluations menus [photo, real or hard] | questions [first] [last] | look-ups | ideas | messages | recipes | posts

Without a word behind it, `menus` reads only our own sample menus. `real` sends menus of real restaurants to Google, so it needs
the owner's yes.

`look-ups` needs no Gemini: it only checks that Kosh finds the right numbers when it is told what to look up.
"""

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable, Iterable, Sequence
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid7

from evaluations import menus, questions
from kosh import ai, restaurants
from kosh.ai import talks
from kosh.assistant import cooking, posting, winning
from kosh.assistant.agent import gathering, thinking
from kosh.assistant.asking import answer
from kosh.assistant.lookups import look_up
from kosh.assistant.privacy import Hidden
from kosh.assistant.queries import Lookup
from kosh.core.context import Context
from kosh.core.database import Database
from kosh.core.words import amount_of
from kosh.counter import here
from kosh.demo.ids import demo_id
from kosh.promote import chats
from kosh.settings import get_settings
from kosh.stock import recipes

TARGET = 95
# Google's free keys take only a few requests in a minute.
SECONDS_FOR_EACH = 13
SAMPLES = ("photo", "hard")
# When Google is busy, the test waits and asks again.
WAITS, MOST_WAITS = 60, 15
TADKA = demo_id("restaurant")


async def _slowly[Item](items: Iterable[Item], calls: int, work: Callable[[Item], Awaitable[None]]) -> None:
    for item in items:
        started = monotonic()
        for waits in range(MOST_WAITS + 1):
            try:
                await work(item)
                break
            except ai.NoAnswer as problem:
                if problem.code != "ai-busy" or waits == MOST_WAITS:
                    raise
                print("Google is busy. The test goes on in a minute.", flush=True)
                await asyncio.sleep(WAITS)
        await asyncio.sleep(max(0, calls * SECONDS_FOR_EACH - (monotonic() - started)))


def _result(what: str, right: int, of: int) -> str:
    percent = right * 100 / of if of else 0
    return f"{what}: {right} of {of} right, {percent:.1f}%. The target is {TARGET}%."


async def read_menus(database: Database, groups: Sequence[str]) -> None:
    totals = {group: [0, 0, 0] for group in groups}

    async def one(case: tuple[str, Path, list[list[object]]]) -> None:
        group, path, expected = case
        right, dishes, unnoticed = menus.score(expected, await menus.read(database, TADKA, path))
        totals[group] = [a + b for a, b in zip(totals[group], (right, dishes, len(unnoticed)), strict=True)]
        print(f"{path.name}: {right} of {dishes}", *(f"  without a warning: {each}" for each in unnoticed), sep="\n", flush=True)  # fmt: skip

    try:
        await _slowly([(group, *case) for group in groups for case in menus.cases(group)], 1, one)
    finally:
        for group, (right, dishes, unnoticed) in totals.items():
            print(_result(f"Menus, {menus.GROUPS[group]}", right, dishes), f"{unnoticed} mistakes without a warning.")


async def _place(database: Database) -> tuple[dict[str, UUID], Context]:
    async with database.transaction(TADKA) as tx:
        context = Context(tx, restaurant=TADKA)
        outlets = {name: own for own, name in await restaurants.outlets(context)}
        context.outlet = next(iter(outlets.values()))
        return outlets, context


async def ask_questions(database: Database, first: int, last: int) -> None:
    outlets, context = await _place(database)
    right = 0
    chosen = [each for each in questions.every() if first <= each.id <= last]

    async def one(asked: questions.Question) -> None:
        nonlocal right
        turn = uuid7()
        async with database.transaction(TADKA) as tx:
            context.tx = tx
            today = (await here(context)).opening_day
            truth = await questions.truth_of(tx, asked, outlets, today)
            context.person = await tx.value("select id from identity.people order by id limit 1")
            await talks.add_turn(context, uuid7(), turn, asked.question)
        await answer(database, TADKA, {"turn": str(turn)})
        async with database.transaction(TADKA) as tx:
            context.tx = tx
            row = await talks.turn(context, turn)
        if row is None or row.state != "answered":
            print(
                f"No answer to question {asked.id}: {row and row.problem} To go on later: kosh check-ai questions {asked.id}"
            )
            raise ai.NoAnswer("ai-limit" if row and "limit" in row.problem else "ai-busy", "Google does not answer.")
        is_right = questions.is_right(asked, truth, row.answer["text"], row.looked_up["choice"])
        right += is_right
        print(f"{asked.id} {'right' if is_right else 'WRONG'}: {asked.question}\n    {row.answer['text']}", flush=True)
        if not is_right:
            print(f"    Right: {truth}\n    Looked up: {row.looked_up['choice']}")

    await _slowly(chosen, 2, one)
    print(_result(f"Questions {first} to {min(last, chosen[-1].id)}", right, len(chosen)))


async def check_look_ups(database: Database) -> list[str]:
    """The questions for which Kosh's own figures are wrong."""
    outlets, context = await _place(database)
    wrong = []
    async with database.transaction(TADKA) as tx:
        context.tx = tx
        today = (await here(context)).opening_day
        every = await restaurants.outlets(context)
        for asked in questions.every():
            choice = questions.right_look_up(asked)
            if choice is None:
                continue
            found = await look_up(context, Lookup.model_validate(choice), every, Hidden())
            truth = await questions.truth_of(tx, asked, outlets, today)
            said = f"{found.plain} {ai.quoted(found.facts)}"
            if not questions.has_truth(asked, truth, said, {"lookups": [choice], "cannot": ""}):
                wrong.append(f"{asked.id}: {asked.question} Right: {truth}. Kosh: {said}")
    return wrong


async def suggest(database: Database) -> None:
    """Prints what Kosh thinks of the sample restaurant, for a person to judge."""
    _, context = await _place(database)
    async with database.transaction(TADKA) as tx:
        context.tx = tx
        known = await gathering.gather(context, await here(context), [])
    if known is None:
        raise SystemExit("There are too few bills.")
    print("Kosh reads:", *(f"{name} {fact.about}: {fact.text()[:300]}" for name, fact in known.facts.items()), sep="\n")
    thoughts = await thinking.think(database, TADKA, known)
    print("\nLooked closer:", *(f"{name} {fact.about}: {fact.text()[:200]}" for name, fact in list(known.facts.items())[len(gathering.FIRST) :]), sep="\n")  # fmt: skip
    print("\nInsights:", *(f"- {each['text']}" for each in thoughts.insights), sep="\n")
    for idea in thoughts.ideas:
        print(f"\n[{idea.kind}, {idea.area}] {idea.title}\n  {idea.reason}\n  {idea.why}", json.dumps(idea.facts | {"blocks": "", "goal": idea.goal}, ensure_ascii=False, indent=1), sep="\n")  # fmt: skip


async def write_messages(database: Database) -> None:
    """Prints what Kosh would write to guests who stopped coming."""
    _, context = await _place(database)
    async with database.transaction(TADKA) as tx:
        context.tx = tx
        work = await winning.prepare(context, await here(context))
    print("Kosh reads:", json.dumps(work.data, ensure_ascii=False, indent=1))
    written = await winning.compose(database, TADKA, work)
    print(f"\n{len(written)} of {len(work.guests)} messages are good:")
    for each in written:
        print(f"\n[{each.percent or 'only words'}] {each.reason}\n  {each.message}")


class _Undo(Exception):
    """Nothing of an evaluation stays in the database."""


async def write_recipes(database: Database) -> None:
    """Forgets the recipes of some sample dishes, lets Kosh write them, and prints both side by side."""
    _, context = await _place(database)
    try:
        async with database.transaction(TADKA) as tx:
            context.tx = tx
            forgotten = dict(list((await recipes.lines(context)).items())[: cooking.AT_ONCE])
            for dish in forgotten:
                await recipes.remove(context, dish)
            work = await cooking.prepare(context)
            raise _Undo
    except _Undo:
        pass
    print("Kosh reads:", json.dumps(work.data, ensure_ascii=False, indent=1))
    names = {dish.id: dish.name for dish in work.dishes.values()}
    for each in await cooking.compose(database, TADKA, work):
        own = {part.name: amount_of(part.quantity, part.unit) for part in forgotten[each.dish] if part.item_id}
        wrote = {part.name: amount_of(part.quantity, part.unit) for part in each.parts}
        print(f"\n{names[each.dish]}\n  sample {own}\n  Kosh   {wrote} {each.note}")


TALKS = [
    ["Tuesday evenings are quiet, help me", "I like the first one"],
    ["Post about our Gajar Halwa, winter special, no discount", "Thoda aur festive karo, and use darker colours"],
    ["Free dessert on Saturday night?"],
]


async def talk_about_posts(database: Database) -> None:
    """Prints a few talks about posts."""
    _, context = await _place(database)
    context.person = uuid7()
    for talk in TALKS:
        chat = uuid7()
        for said in talk:
            turn = uuid7()
            async with database.transaction(TADKA) as tx:
                context.tx = tx
                await chats.say(context, chat, turn, said)
            started = monotonic()
            await posting.answer(database, TADKA, {"turn": str(turn)})
            async with database.transaction(TADKA) as tx:
                context.tx = tx
                row = await chats.turn(context, turn)
            print(f"\n>>> {said}   [{monotonic() - started:.0f} s]")
            print(row.problem if row and row.problem else json.dumps(row and row.answer, ensure_ascii=False, indent=1))


async def main(what: str, *more: str) -> None:
    database = Database(get_settings().database_url.get_secret_value(), connections=0)
    try:
        if what == "look-ups":
            wrong = await check_look_ups(database)
            if wrong:
                raise SystemExit("\n".join(wrong))
            print("Kosh finds every right number.")
            return
        if get_settings().ai == "none":
            raise SystemExit("KOSH_GEMINI_KEY is missing in .env. The README says how to get one.")
        talks.ASKED_AT_ONCE = talks.A_DAY = 1000
        if what == "questions":
            first, last = (*(int(each) for each in more), *(1, 1000)[len(more) :])
            await ask_questions(database, first, last)
        elif what == "ideas":
            await suggest(database)
        elif what == "messages":
            await write_messages(database)
        elif what == "recipes":
            await write_recipes(database)
        elif what == "posts":
            await talk_about_posts(database)
        elif what == "menus":
            await read_menus(database, more or SAMPLES)
        else:
            raise SystemExit(__doc__)
    except ai.NoAnswer as problem:
        raise SystemExit(problem.detail) from None
    finally:
        await database.close()


if __name__ == "__main__":
    asyncio.run(main(*(sys.argv[1:] or ["help"])))
