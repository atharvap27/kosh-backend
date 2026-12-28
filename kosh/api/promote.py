"""Promote in the Back office: posts with a poster, for customers who agreed to offers."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Body
from sqlalchemy import Row

from kosh import messaging, promote
from kosh.api import promote_shapes as shape
from kosh.api.access import may, office_right
from kosh.api.menu_shapes import SavedFile
from kosh.api.routing import changes, reads
from kosh.assistant import writing
from kosh.core import files
from kosh.core.context import Context
from kosh.core.times import from_milliseconds, milliseconds, now
from kosh.counter import here, offers
from kosh.menu import editing
from kosh.promote import suggested
from kosh.stock import recipes

router = APIRouter()
may_manage = office_right("customers.manage")


def _post(row: Row[Any], written: int, sent: int) -> shape.Post:
    goes_on = row.state == "sending" and row.goes_at > now()
    return shape.Post(
        id=row.id, offer=row.offer, language=row.language, caption=row.caption, caption_hindi=row.caption_hindi,
        poster=shape.Poster(**row.poster, photo=row.photo_id), channels=row.channels, group=row.audience,
        status="goes-on" if goes_on else row.state, at=milliseconds(row.went_at or row.goes_at), written=written, sent=sent,
    )  # fmt: skip


@router.get("/office/promote")
@reads(may_manage)
async def get_promote(context: Context) -> shape.PromotePage:
    place = await here(context)
    posts = await promote.every_post(context)
    reached = await messaging.reached(context, [post.id for post in posts])
    costs = (
        {dish: recipes.cost_of(parts) for dish, parts in (await recipes.lines(context)).items()}
        if await may(context, "stock.manage")
        else {}
    )
    return shape.PromotePage(
        ideas=[
            shape.OfferIdea(id=row.id, title=row.title, reason=row.reason, expected=row.expected, offer=row.offer)
            for row in await suggested.open_now(context, place.calendar_day)
        ],
        posts=[_post(post, *reached.get(post.id, (0, 0))) for post in posts],
        dishes=[
            shape.PosterDish(
                code=dish.code, name=dish.name, food=dish.food, popular=dish.popular, photo=dish.photo, cost=costs.get(dish_id),
            )
            for dish_id, dish, _ in await editing.every_dish(context, place.outlet)
        ],
        can_message=len(await offers.who_gets_it(context, place, None)), most_a_day=offers.MOST_A_DAY,
        restaurant=place.details.name, outlet=place.details.outlet, phone=place.details.phone,
    )  # fmt: skip


@router.post("/office/posts/photos")
@changes(may_manage)
async def add_poster_photo(
    context: Context, body: Annotated[bytes, Body(media_type="application/octet-stream")]
) -> SavedFile:
    """The post keeps the ID once it is saved."""
    return SavedFile(id=await files.add(context, "poster-photo", body))


@router.post("/office/offers/{offer}/refuse", status_code=204)
@changes(may_manage)
async def refuse_offer(context: Context, offer: UUID) -> None:
    await suggested.refuse(context, offer)
    context.changed("promote")


@router.post("/office/offers/restore", status_code=204)
@changes(may_manage)
async def restore_offers(context: Context, body: shape.RefusedOffers) -> None:
    await suggested.restore(context, body.id)
    context.changed("promote")


@router.post("/office/posts/words", status_code=204)
@changes(may_manage)
async def write_post(context: Context, body: shape.PostWords) -> None:
    """Gemini writes them a few seconds later. If it cannot, the app writes plain words itself."""
    await writing.ask(context, body.id, body.offer)


@router.get("/office/posts/words/{wording}")
@reads(may_manage)
async def get_post_words(context: Context, wording: UUID) -> shape.PostWording:
    row = await suggested.wording(context, wording)
    return shape.PostWording(state=row.state, words=shape.WrittenWords(**row.words) if row.words else None)


@router.put("/office/posts/{post}", status_code=204)
@changes(may_manage)
async def save_post(context: Context, post: UUID, body: shape.PostDraft) -> None:
    draft = promote.Draft(
        body.offer, body.language, body.caption, body.caption_hindi, body.poster.model_dump(exclude={"photo"}),
        body.poster.photo, body.channels, body.group,
    )  # fmt: skip
    await promote.save(context, post, draft)
    context.changed("promote")


@router.delete("/office/posts/{post}", status_code=204)
@changes(may_manage)
async def delete_post(context: Context, post: UUID) -> None:
    await promote.delete(context, post)
    context.changed("promote")


@router.post("/office/posts/{post}/publish")
@changes(may_manage)
async def publish_post(context: Context, post: UUID, body: shape.Publishing) -> bool:
    """False: messages are only written down, because there is no connection to WhatsApp for offers yet."""
    await offers.publish(context, post, body.channels, from_milliseconds(body.at) if body.at is not None else None)
    return False


@router.post("/office/posts/{post}/unschedule", status_code=204)
@changes(may_manage)
async def unschedule_post(context: Context, post: UUID) -> None:
    await promote.take_back(context, post)
    context.changed("promote")
