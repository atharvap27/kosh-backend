"""Posts and posters for guests."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from kosh.api.shapes import Food, Line, Shape, Text

type PostLanguage = Literal["english", "hindi", "both"]
# "sending" is right now. "goes-on" waits for tomorrow, because only so many people get a message in a day.
type PostStatus = Literal["draft", "scheduled", "sending", "goes-on", "done"]
# Kosh is not connected to the others.
type Channel = Literal["whatsapp"]
# WhatsApp takes 1024 letters.
Caption = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
GroupId = Annotated[str, StringConstraints(min_length=1, max_length=40)]


class Poster(Shape):
    headline: Line
    lines: Text
    headline_hindi: Line
    lines_hindi: Text
    design: Annotated[int, Field(ge=0, le=9)]
    # Codes of dishes.
    dishes: tuple[int, int]
    photo: UUID | None


class PostDraft(Shape):
    offer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    language: PostLanguage
    caption: Caption
    caption_hindi: Caption
    poster: Poster
    channels: Annotated[list[Channel], Field(max_length=1)]
    # A group of customers, or null for everyone who agreed.
    group: GroupId | None


class Post(PostDraft):
    id: UUID
    status: PostStatus
    # When it goes out, or went out.
    at: int | None
    # For how many people Kosh wrote a message, and how many of them left Kosh.
    written: int
    sent: int


class PosterDish(Shape):
    code: int
    name: str
    food: Food
    popular: bool
    photo: UUID | None
    # What one plate costs. Null without a recipe, and for people who do not manage the stock.
    cost: int | None


class OfferIdea(Shape):
    id: UUID
    title: str
    reason: str
    # What it may bring. Empty if Kosh cannot know.
    expected: str
    offer: str


class PostWords(Shape):
    # Made by the app.
    id: UUID
    offer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class WrittenWords(Shape):
    headline: str
    lines: str
    headline_hindi: str
    lines_hindi: str
    caption: str
    caption_hindi: str


class PostWording(Shape):
    state: Literal["waiting", "written", "failed"]
    words: WrittenWords | None


class RefusedOffers(Shape):
    # Null: bring back all of them.
    id: UUID | None


class PromotePage(Shape):
    ideas: list[OfferIdea]
    posts: list[Post]
    dishes: list[PosterDish]
    # Everyone who agreed to offers.
    can_message: int
    most_a_day: int
    restaurant: str
    outlet: str
    phone: str


class Publishing(Shape):
    channels: Annotated[list[Channel], Field(min_length=1, max_length=1)]
    # Null: right away.
    at: Annotated[int, Field(ge=0, le=4_102_444_800_000)] | None
