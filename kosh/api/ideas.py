"""Suggestions in the Back office: only for owners, because an approval can change orders, the roster and messages."""

from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import Row

from kosh import ai, restaurants
from kosh.ai import ideas, lessons
from kosh.api.access import owner
from kosh.api.routing import changes, reads
from kosh.api.shapes import Shape
from kosh.assistant.ideas import deciding, showing
from kosh.core import redis
from kosh.core.context import Context
from kosh.core.problems import refused
from kosh.counter import here

router = APIRouter(prefix="/office/ideas")
type State = Literal["waiting", "approved", "dismissed"]
ALL_OUTLETS = "All outlets"


class IdeaMessage(Shape):
    label: str
    text: str


class IdeaExtra(Shape):
    label: str
    on: bool


class IdeaPrice(Shape):
    label: str
    amount: int


class IdeaPlan(Shape):
    # Null if the owner has nothing to word.
    message: IdeaMessage | None
    when: str
    when_options: list[str]
    outlet: str
    until: date
    extra: IdeaExtra | None
    # Null if the idea has no price to choose.
    price: IdeaPrice | None


class IdeaMeasure(Shape):
    # Such as "Of 100 ratings, food was cold".
    label: str
    before: str
    after: str


class IdeaResult(Shape):
    # Paise a month, or once. Null if it is too early, or if the idea aims at something else than money.
    actual: int | None
    verdict: showing.Verdict
    chart: dict[str, Any] | None
    measured: IdeaMeasure | None


class Idea(Shape):
    id: UUID
    what: ideas.Kind
    # What it is good for, such as "Save money".
    kind: str
    title: str
    reason: str
    expected: str
    # Paise. Null if nobody can know it before.
    worth: int | None
    why: str
    evidence: list[dict[str, Any]]
    # What Kosh saw, in sentences, and which of its lessons it used.
    saw: list[str]
    learned: list[str]
    # What to do, if people have to do it.
    steps: list[str]
    remark: str
    plan: IdeaPlan
    approved_text: str
    status: State
    decided_on: date | None
    dismissed_because: str | None
    result: IdeaResult | None


class Earned(Shape):
    amount: int
    # When the first of them was approved.
    since: date


class IdeaList(Shape):
    ideas: list[Idea]
    counts: dict[State, int]
    # What approved ideas brought in or saved so far.
    earned: Earned | None
    # Whether Kosh thinks right now, and why the last try did not work.
    is_looking: bool
    problem: str | None


class ChosenPlan(Shape):
    message: Annotated[str, Field(max_length=500)] | None
    when: Annotated[str, Field(max_length=80)]
    # The name of an outlet, or "All outlets".
    outlet: Annotated[str, Field(max_length=80)]
    until: date
    extra: bool
    price: Annotated[int, Field(gt=0, le=10_000_000)] | None = None


class Dismissal(Shape):
    because: Annotated[str, Field(min_length=1, max_length=300)]


async def _idea(context: Context, row: Row[Any], outlets: dict[UUID, str], result: showing.Result | None) -> Idea:
    context.outlet = row.outlet_id
    today = (await here(context)).calendar_day
    plan, view = showing.plan_of(row, today), showing.shown(row)
    chosen = row.plan or {
        "message": plan.message and plan.message[1], "when": plan.when[0], "outlet": str(row.outlet_id),
        "until": (today + showing.RUNS_FOR).isoformat(), "extra": plan.extra is not None,
        "price": plan.price and plan.price[1],
    }  # fmt: skip
    return Idea(
        id=row.id, what=row.kind, kind=view.kind, title=row.title, reason=row.reason, expected=view.expected, worth=row.worth,
        why=row.why, evidence=view.evidence, remark=view.remark, approved_text=view.approved, status=row.state,
        plan=IdeaPlan(
            message=IdeaMessage(label=plan.message[0], text=chosen["message"]) if plan.message else None,
            when=chosen["when"], when_options=plan.when, until=chosen["until"],
            outlet=outlets.get(UUID(chosen["outlet"]), row.outlet) if chosen["outlet"] else ALL_OUTLETS,
            extra=IdeaExtra(label=plan.extra, on=chosen["extra"]) if plan.extra else None,
            price=IdeaPrice(label=plan.price[0], amount=chosen["price"]) if plan.price else None,
        ),
        decided_on=row.decided_on, dismissed_because=row.because,
        saw=row.facts.get("saw", []), learned=row.facts.get("learned", []), steps=row.facts.get("steps", []),
        result=_measured(result) if result else None,
    )  # fmt: skip


def _measured(result: showing.Result) -> IdeaResult:
    seen = result.measured
    measure = IdeaMeasure(label=seen.label, before=seen.before_text, after=seen.after_text) if seen else None
    return IdeaResult(actual=result.actual, verdict=result.verdict, chart=result.chart, measured=measure)


async def _result(context: Context, row: Row[Any], outlets: dict[UUID, str]) -> showing.Result | None:
    if row.state != "approved":
        return None
    context.outlet = row.outlet_id
    return await showing.result_of(context, row, await here(context), list(outlets))


@router.get("")
@reads(owner)
async def get_ideas(context: Context, status: State) -> IdeaList:
    looked = await ideas.last_look(context)
    outlets, rows = dict(await restaurants.outlets(context)), await ideas.every(context)
    results = {row.id: await _result(context, row, outlets) for row in rows}
    working = [(row.decided_on, result.earned) for row in rows if (result := results[row.id])]
    earned = sum(amount for _, amount in working)
    return IdeaList(
        ideas=[await _idea(context, row, outlets, results[row.id]) for row in rows if row.state == status],
        counts={"waiting": 0, "approved": 0, "dismissed": 0} | {state: sum(row.state == state for row in rows) for state in ("waiting", "approved", "dismissed")},
        earned=Earned(amount=earned, since=min(day for day, _ in working)) if earned else None,
        is_looking=looked is not None and looked.is_looking, problem=looked.problem if looked else None,
    )  # fmt: skip


@router.post("/look", status_code=204)
@changes(owner)
async def look_now(context: Context) -> None:
    """Kosh thinks about the outlet that is open. It takes a minute or two, so the answer comes by itself."""
    ai.check_connected()
    await redis.limit(
        f"look:{context.outlet_id}", 3, 86_400, "Kosh can look again tomorrow. It also looks by itself every night."
    )
    if not await ideas.look_started(context, (await here(context)).calendar_day):
        raise refused("Kosh is looking already.")
    await context.later("ideas.look", outlet=str(context.outlet_id))
    context.changed("ideas")


# ---------- what Kosh has learned
class Lesson(Shape):
    id: UUID
    kind: lessons.Kind
    text: str
    day: date


class OwnLesson(Shape):
    text: Annotated[str, Field(min_length=1, max_length=300)]


@router.get("/lessons")
@reads(owner)
async def get_lessons(context: Context) -> list[Lesson]:
    """Of the outlet that is open, the newest first."""
    zone = ZoneInfo((await here(context)).zone)
    return [
        Lesson(id=row.id, kind=row.kind, text=row.lesson, day=row.learned_at.astimezone(zone).date())
        for row in await lessons.every(context)
    ]


@router.post("/lessons", status_code=204)
@changes(owner)
async def tell_kosh(context: Context, body: OwnLesson) -> None:
    """Something that Kosh should always keep in mind here."""
    await lessons.learn(context, "owner", body.text.strip())
    context.changed("ideas")


@router.delete("/lessons/{lesson}", status_code=204)
@changes(owner)
async def forget_lesson(context: Context, lesson: UUID) -> None:
    await lessons.remove(context, lesson)
    context.changed("ideas")


# ---------- one idea
@router.get("/{idea}")
@reads(owner)
async def get_idea(context: Context, idea: UUID) -> Idea | None:
    """Null if it is too old."""
    outlets = dict(await restaurants.outlets(context))
    row = next((row for row in await ideas.every(context) if row.id == idea), None)
    return await _idea(context, row, outlets, await _result(context, row, outlets)) if row else None


@router.post("/{idea}/approve", status_code=204)
@changes(owner)
async def approve_idea(context: Context, idea: UUID, body: ChosenPlan) -> None:
    by_name = {name: outlet for outlet, name in await restaurants.outlets(context)}
    outlet = None if body.outlet == ALL_OUTLETS else by_name.get(body.outlet, UUID(int=0))
    await deciding.approve(
        context, idea, deciding.Wish(body.message, body.when, outlet, body.until, body.extra, body.price)
    )


@router.post("/{idea}/dismiss", status_code=204)
@changes(owner)
async def dismiss_idea(context: Context, idea: UUID, body: Dismissal) -> None:
    await deciding.dismiss(context, idea, body.because.strip())


@router.post("/{idea}/bring-back", status_code=204)
@changes(owner)
async def bring_back_idea(context: Context, idea: UUID) -> None:
    await deciding.bring_back(context, idea)
