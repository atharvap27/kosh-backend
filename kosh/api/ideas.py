"""Suggestions in the Back office: only for owners, because an approval can change orders, the roster and messages."""

from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import Row

from kosh import restaurants
from kosh.ai import ideas
from kosh.api.access import owner
from kosh.api.routing import changes, reads
from kosh.api.shapes import Shape
from kosh.assistant.ideas import deciding, showing
from kosh.core.context import Context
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


class IdeaPlan(Shape):
    # Null if the owner has nothing to word.
    message: IdeaMessage | None
    when: str
    when_options: list[str]
    outlet: str
    until: date
    extra: IdeaExtra | None


class IdeaResult(Shape):
    # Paise a month, or once.
    actual: int | None
    verdict: Literal["better", "as-expected", "below", "too-early"]
    chart: dict[str, Any]


class Idea(Shape):
    id: UUID
    what: ideas.Kind
    # What it is good for, such as "Save money".
    kind: str
    title: str
    reason: str
    expected: str
    worth: int
    why: str
    evidence: list[dict[str, Any]]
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


class ChosenPlan(Shape):
    message: Annotated[str, Field(max_length=500)] | None
    when: Annotated[str, Field(max_length=80)]
    # The name of an outlet, or "All outlets".
    outlet: Annotated[str, Field(max_length=80)]
    until: date
    extra: bool


class Dismissal(Shape):
    because: Annotated[str, Field(min_length=1, max_length=300)]


async def _idea(context: Context, row: Row[Any], outlets: dict[UUID, str], result: showing.Result | None) -> Idea:
    context.outlet = row.outlet_id
    today = (await here(context)).calendar_day
    plan, view = showing.plan_of(row, today), showing.shown(row)
    chosen = row.plan or {
        "message": plan.message and plan.message[1], "when": plan.when[0], "outlet": str(row.outlet_id),
        "until": (today + showing.RUNS_FOR).isoformat(), "extra": plan.extra is not None,
    }  # fmt: skip
    return Idea(
        id=row.id, what=row.kind, kind=view.kind, title=row.title, reason=row.reason, expected=view.expected, worth=row.worth,
        why=row.why, evidence=view.evidence, remark=view.remark, approved_text=view.approved, status=row.state,
        plan=IdeaPlan(
            message=IdeaMessage(label=plan.message[0], text=chosen["message"]) if plan.message else None,
            when=chosen["when"], when_options=plan.when, until=chosen["until"],
            outlet=outlets.get(UUID(chosen["outlet"]), row.outlet) if chosen["outlet"] else ALL_OUTLETS,
            extra=IdeaExtra(label=plan.extra, on=chosen["extra"]) if plan.extra else None,
        ),
        decided_on=row.decided_on, dismissed_because=row.because,
        result=IdeaResult(actual=result.actual, verdict=result.verdict, chart=result.chart) if result else None,
    )  # fmt: skip


async def _result(context: Context, row: Row[Any], outlets: dict[UUID, str]) -> showing.Result | None:
    if row.state != "approved":
        return None
    context.outlet = row.outlet_id
    return await showing.result_of(context, row, await here(context), list(outlets))


@router.get("")
@reads(owner)
async def get_ideas(context: Context, status: State) -> IdeaList:
    outlets, rows = dict(await restaurants.outlets(context)), await ideas.every(context)
    results = {row.id: await _result(context, row, outlets) for row in rows}
    working = [(row.decided_on, result.earned) for row in rows if (result := results[row.id])]
    earned = sum(amount for _, amount in working)
    return IdeaList(
        ideas=[await _idea(context, row, outlets, results[row.id]) for row in rows if row.state == status],
        counts={"waiting": 0, "approved": 0, "dismissed": 0} | {state: sum(row.state == state for row in rows) for state in ("waiting", "approved", "dismissed")},
        earned=Earned(amount=earned, since=min(day for day, _ in working)) if earned else None,
    )  # fmt: skip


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
    await deciding.approve(context, idea, deciding.Wish(body.message, body.when, outlet, body.until, body.extra))


@router.post("/{idea}/dismiss", status_code=204)
@changes(owner)
async def dismiss_idea(context: Context, idea: UUID, body: Dismissal) -> None:
    await deciding.dismiss(context, idea, body.because.strip())


@router.post("/{idea}/bring-back", status_code=204)
@changes(owner)
async def bring_back_idea(context: Context, idea: UUID) -> None:
    await deciding.bring_back(context, idea)
