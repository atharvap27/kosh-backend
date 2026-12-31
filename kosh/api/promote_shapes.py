"""Posts and posters for guests."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from kosh.api.shapes import Food, Line, Shape, Text

type PostLanguage = Literal["english", "hindi", "both"]
# "sending" is right now. "goes-on" waits for tomorrow, because only so many people get a message in a day.
type PostStatus = Literal["draft", "scheduled", "sending", "goes-on", "done"]
type Channel = Literal["whatsapp", "instagram"]
# WhatsApp takes 1024 letters.
Caption = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
GroupId = Annotated[str, StringConstraints(min_length=1, max_length=40)]


Colour = Annotated[str, StringConstraints(pattern=r"^#[0-9a-f]{6}$")]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=28)]


class PosterArt(Shape):
    """How Kosh designed a poster."""

    layout: Literal["photo-full", "photo-top", "photo-round", "big-price", "menu-card", "bold-words"]
    background: Colour
    ink: Colour
    accent: Colour
    motif: Literal["none", "marigold", "lamps", "rain", "leaves", "stars", "kites", "steam", "rays", "paisley", "confetti", "hearts"]  # fmt: skip
    typeface: Literal["modern", "royal", "painted"]
    kicker: ShortText
    badge: ShortText
    # What a photo for it would show.
    picture: Annotated[str, StringConstraints(max_length=600)]
    tags: Annotated[list[Annotated[str, StringConstraints(max_length=40)]], Field(max_length=8)]


class Poster(Shape):
    headline: Line
    lines: Text
    headline_hindi: Line
    lines_hindi: Text
    design: Annotated[int, Field(ge=0, le=9)]
    # Codes of dishes.
    dishes: tuple[int, int]
    photo: UUID | None
    # Null for the simple designs.
    art: PosterArt | None = None


class PostDraft(Shape):
    offer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    language: PostLanguage
    caption: Caption
    caption_hindi: Caption
    poster: Poster
    channels: Annotated[list[Channel], Field(max_length=2)]
    # A group of customers, or null for everyone who agreed.
    group: GroupId | None


class OnInstagram(Shape):
    # "sample": a stand-in took it, and nothing is on Instagram.
    state: Literal["waiting", "posted", "failed", "sample"]
    link: str
    problem: str | None


class Post(PostDraft):
    id: UUID
    status: PostStatus
    # When it goes out, or went out.
    at: int | None
    # For how many people Kosh wrote a message, and how many of them left Kosh.
    written: int
    sent: int
    # Null if it was not for Instagram, or its time has not come.
    instagram: OnInstagram | None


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


class TalkedOption(Shape):
    title: str
    why: str
    offer: str
    # What it costs on the menu, and what it earns. Empty without recipes.
    earns: str


class TalkedPost(WrittenWords):
    offer: str
    dishes: list[int]
    art: PosterArt


class TalkTurn(Shape):
    id: UUID
    said: str
    state: Literal["waiting", "answered", "failed"]
    problem: str | None
    reply: str
    options: list[TalkedOption]
    post: TalkedPost | None


class Say(Shape):
    # Made by the app.
    id: UUID
    said: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class RefusedOffers(Shape):
    # Null: bring back all of them.
    id: UUID | None


class InstagramAccount(Shape):
    # "not-possible": this server is not registered at Instagram.
    state: Literal["not-possible", "off", "connected", "ended"]
    username: str
    # A stand-in. Nothing reaches the real Instagram.
    is_sample: bool


class PromotePage(Shape):
    ideas: list[OfferIdea]
    posts: list[Post]
    dishes: list[PosterDish]
    # Everyone who agreed to offers.
    can_message: int
    most_a_day: int
    instagram: InstagramAccount
    restaurant: str
    outlet: str
    phone: str


class Publishing(Shape):
    channels: Annotated[list[Channel], Field(min_length=1, max_length=2)]
    # The finished poster as a JPEG, for Instagram.
    picture: UUID | None = None
    # Null: right away.
    at: Annotated[int, Field(ge=0, le=4_102_444_800_000)] | None
