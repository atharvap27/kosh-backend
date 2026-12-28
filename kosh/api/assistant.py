"""Ask Kosh in the Back office. Only owners can ask, because the answers can be about everything."""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field

from kosh.ai import talks
from kosh.api.access import owner
from kosh.api.routing import changes, reads
from kosh.api.shapes import Shape
from kosh.assistant import acting, asking
from kosh.core.context import Context
from kosh.core.problems import not_found
from kosh.core.times import milliseconds

router = APIRouter(prefix="/office")


class Question(Shape):
    # Made by the app, so that asking twice asks once.
    id: UUID
    question: Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]


class Link(Shape):
    label: str
    to: str


class WorkedOut(Shape):
    steps: list[str]
    sources: list[tuple[str, str]]
    sure: str
    link: Link | None


class PreparedChange(Shape):
    title: str
    table: dict[str, Any]
    detail: str
    # For the window in which the owner edits it.
    change: dict[str, Any]


class Answer(Shape):
    text: str
    # Tables and charts, as the Back office draws them.
    blocks: list[dict[str, Any]]
    next: list[str]
    worked_out_label: str
    worked_out: WorkedOut | None
    action: PreparedChange | None


class Outcome(Shape):
    status: Literal["approved", "cancelled"]
    text: str


class Turn(Shape):
    id: UUID
    question: str
    at: int
    answer: Answer
    outcome: Outcome | None


class Conversation(Shape):
    id: UUID
    turns: list[Turn]


class TurnState(Shape):
    state: Literal["waiting", "answered", "failed"]
    # Why there is no answer.
    problem: str | None


class NewNumbers(Shape):
    # Paise for each outlet, or a quantity for each item.
    numbers: Annotated[list[float], Field(min_length=1, max_length=100)]


class Approval(Shape):
    # The owner was asked a second time and still wants it.
    sure: bool = False


@router.get("/conversations")
@reads(owner)
async def get_conversations(context: Context) -> list[Conversation]:
    """The newest first. Questions without an answer are not kept."""
    found: dict[UUID, Conversation] = {}
    for row in await talks.conversations(context):
        action = PreparedChange(**acting.shown(row.kind, row.change)) if row.kind else None
        turn = Turn(
            id=row.id, question=row.question, at=milliseconds(row.asked_at), answer=Answer.model_validate(row.answer | {"action": action}),
            outcome=Outcome(status=row.decided, text=row.outcome) if row.outcome else None,
        )  # fmt: skip
        found.setdefault(row.conversation_id, Conversation(id=row.conversation_id, turns=[])).turns.append(turn)
    return list(found.values())


@router.post("/conversations/{conversation}/questions", status_code=204)
@changes(owner)
async def ask_question(context: Context, conversation: UUID, body: Question) -> None:
    """The answer comes later. The app makes the conversation's ID too."""
    await asking.ask(context, conversation, body.id, body.question.strip())


@router.get("/questions/{turn}")
@reads(owner)
async def get_question(context: Context, turn: UUID) -> TurnState:
    row = await talks.turn(context, turn)
    if row is None or row.person_id != context.person_id:
        raise not_found("This question")
    return TurnState(state=row.state, problem=row.problem)


@router.put("/actions/{turn}", status_code=204)
@changes(owner)
async def edit_action(context: Context, turn: UUID, body: NewNumbers) -> None:
    await acting.edit(context, turn, body.numbers)


@router.post("/actions/{turn}/approve", status_code=204)
@changes(owner)
async def approve_action(context: Context, turn: UUID, body: Approval) -> None:
    await acting.approve(context, turn, sure=body.sure)


@router.post("/actions/{turn}/cancel", status_code=204)
@changes(owner)
async def cancel_action(context: Context, turn: UUID) -> None:
    await acting.cancel(context, turn)


@router.post("/actions/{turn}/undo", status_code=204)
@changes(owner)
async def undo_action(context: Context, turn: UUID) -> None:
    await acting.undo(context, turn)
