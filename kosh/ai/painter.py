"""Makes one photo from words. Cloudflare draws it: so many photos a day are free there, and it costs nothing without asking."""

import asyncio
import base64
import binascii
import io

import httpx
from PIL import Image, ImageDraw

from kosh.ai.gemini import Busy, NotAccepted, UsedUp
from kosh.settings import get_settings

MODEL = "@cf/black-forest-labs/flux-1-schnell"
ADDRESS = "https://api.cloudflare.com/client/v4/accounts"
STEPS, SECONDS, LONGEST = 4, 60, 2000
# Cloudflare's price once the free photos of a day are used up, in millionths of a dollar for one photo.
COST = 640
# Only the tests use one.
transport: httpx.AsyncBaseTransport | None = None


def model() -> tuple[str, int]:
    """What stands in the cost log."""
    return (MODEL, COST) if get_settings().pictures == "cloudflare" else ("simulated", 0)


async def paint(words: str) -> bytes:
    settings = get_settings()
    if settings.pictures == "simulated":
        return await asyncio.to_thread(_sample, words)
    if settings.cloudflare_token is None:
        raise NotAccepted("no key")
    headers = {"Authorization": f"Bearer {settings.cloudflare_token.get_secret_value()}"}
    try:
        async with httpx.AsyncClient(timeout=SECONDS, transport=transport) as http:
            answer = await http.post(
                f"{ADDRESS}/{settings.cloudflare_account_id}/ai/run/{MODEL}",
                headers=headers,
                json={"prompt": words[:LONGEST], "steps": STEPS},
            )
    except httpx.HTTPError as error:
        raise Busy(type(error).__name__) from None
    if answer.status_code == 429:
        # Too many at once says so too. The free photos of a day are the usual reason.
        raise (UsedUp if "neurons" in answer.text or "4006" in answer.text else Busy)("429")
    if answer.status_code >= 500:
        raise Busy(str(answer.status_code))
    if not answer.is_success:
        raise NotAccepted(str(answer.status_code))
    try:
        return base64.b64decode(answer.json()["result"]["image"], validate=True)
    except KeyError, TypeError, ValueError, binascii.Error:
        raise Busy("no picture in the answer") from None


def _sample(words: str) -> bytes:
    """A stand-in that nobody takes for a photo."""
    shade = sum(words.encode()) % 60
    picture = Image.new("RGB", (512, 512), (120 + shade, 74, 40))
    pen = ImageDraw.Draw(picture)
    pen.ellipse((46, 46, 466, 466), fill=(250, 246, 238))
    pen.ellipse((106, 106, 406, 406), fill=(226, 112 + shade, 42))
    pen.text((256, 256), "SAMPLE", fill=(60, 24, 8), anchor="mm", font_size=60)
    made = io.BytesIO()
    picture.save(made, "JPEG", quality=85)
    return made.getvalue()
