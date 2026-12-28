"""Files such as photos of dishes. On the laptop they are in a folder, online in a private bucket of Supabase Storage.

Browsers never reach the storage itself: the API reads the file and sends it on.
"""

import asyncio
import io
from functools import lru_cache
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID, uuid7

import httpx
from PIL import Image, UnidentifiedImageError

from kosh.core.context import Context
from kosh.core.database import Database, Transaction
from kosh.core.jobs import job
from kosh.core.problems import Problem, refused
from kosh.settings import get_settings

type Kind = Literal["dish-photo", "supplier-bill", "poster-photo"]
MOST_BYTES = 2_000_000
# A small file can hold a huge picture, which would fill the server's memory. The Back office sends 900 x 900 at most.
MOST_PIXELS = 4_000_000
# For lists. The longest side, sharp on a phone.
SMALL = 320
SMALL_TYPE = "image/webp"
BUCKET = "kosh"
# How each kind of picture starts. The name of a file and what the browser says about it prove nothing.
STARTS = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png"}


class Storage(Protocol):
    async def put(self, name: str, content: bytes, content_type: str) -> None: ...
    async def get(self, name: str) -> bytes | None: ...
    async def remove(self, name: str) -> None: ...


class Folder:
    def __init__(self, folder: str) -> None:
        self.folder = Path(folder)

    async def put(self, name: str, content: bytes, content_type: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread((self.folder / name).write_bytes, content)

    async def get(self, name: str) -> bytes | None:
        try:
            return await asyncio.to_thread((self.folder / name).read_bytes)
        except FileNotFoundError:
            return None

    async def remove(self, name: str) -> None:
        (self.folder / name).unlink(missing_ok=True)


class Supabase:
    """The REST interface of Supabase Storage. Secret keys go into the header `apikey`, never into `Authorization`."""

    def __init__(self, url: str, key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.address = f"{url.rstrip('/')}/storage/v1"
        self.headers = {"apikey": key}
        self.transport = transport

    async def _ask(self, method: str, path: str, **more: object) -> httpx.Response:
        async with httpx.AsyncClient(timeout=20, transport=self.transport) as http:
            headers = self.headers | more.pop("headers", {})  # type: ignore[operator]
            return await http.request(method, f"{self.address}/{path}", headers=headers, **more)  # type: ignore[arg-type]

    async def put(self, name: str, content: bytes, content_type: str) -> None:
        async def send() -> httpx.Response:
            # Sending it twice is fine.
            headers = {"Content-Type": content_type, "x-upsert": "true"}
            return await self._ask("POST", f"object/{BUCKET}/{name}", content=content, headers=headers)

        answer = await send()
        if _is_missing(answer):
            # The first file ever.
            await self._ask("POST", "bucket", json={"id": BUCKET, "name": BUCKET, "public": False})
            answer = await send()
        answer.raise_for_status()

    async def get(self, name: str) -> bytes | None:
        answer = await self._ask("GET", f"object/authenticated/{BUCKET}/{name}")
        if _is_missing(answer):
            return None
        return answer.raise_for_status().content

    async def remove(self, name: str) -> None:
        answer = await self._ask("DELETE", f"object/{BUCKET}/{name}")
        if not _is_missing(answer):
            answer.raise_for_status()


def _is_missing(answer: httpx.Response) -> bool:
    """Supabase says 400 for a missing file, and puts the 404 into the answer."""
    return answer.status_code == 404 or (answer.status_code == 400 and '"404"' in answer.text)


@lru_cache
def storage() -> Storage | None:
    settings = get_settings()
    if settings.supabase_secret_key:
        return Supabase(settings.supabase_url, settings.supabase_secret_key.get_secret_value())
    return Folder(settings.files_folder) if settings.files_folder else None


def picture_type(content: bytes) -> str | None:
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return next((name for start, name in STARTS.items() if content.startswith(start)), None)


def _small(content: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(content), formats=["JPEG", "PNG", "WEBP"]) as picture:
            if picture.width * picture.height > MOST_PIXELS:
                raise Problem(413, "too-large", "This photo is too large. Choose one of at most 4 megapixels.")
            picture.thumbnail((SMALL, SMALL))
            made = io.BytesIO()
            picture.convert("RGB").save(made, "WEBP", quality=75)
            return made.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as error:
        raise refused("This photo did not open. Choose another one.") from error


def _name(file: UUID, *, is_small: bool) -> str:
    return f"{file}-small" if is_small else str(file)


async def add(context: Context, kind: Kind, content: bytes) -> UUID:
    if len(content) > MOST_BYTES:
        raise Problem(413, "too-large", "This photo is too large. Choose one of at most 2 MB.")
    content_type = picture_type(content)
    if content_type is None:
        raise refused("Kosh takes JPG, PNG and WebP photos.")
    place = storage()
    if place is None:
        raise refused("Kosh has no place for photos yet. Everything else is saved without a photo.")
    small = await asyncio.to_thread(_small, content)
    file = uuid7()
    await context.tx.run(
        "insert into core.files (id, restaurant_id, kind, content_type, size, person_id)"
        " values (:id, :restaurant, :kind, :type, :size, :person)",
        id=file, restaurant=context.restaurant_id, kind=kind, type=content_type, size=len(content), person=context.person,
    )  # fmt: skip
    try:
        await place.put(_name(file, is_small=False), content, content_type)
        await place.put(_name(file, is_small=True), small, SMALL_TYPE)
    except httpx.HTTPError as error:
        raise Problem(503, "no-storage", "The photo was not saved. Try again in a moment.") from error
    return file


async def type_of(tx: Transaction, file: UUID) -> str | None:
    """For anyone who knows the ID, such as a guest. None if there is no such file."""
    if await tx.value("select core.enter_by_file(:id)", id=file) is None:
        return None
    content_type: str = await tx.value("select content_type from core.files where id = :id", id=file)
    return content_type


async def read(file: UUID, *, is_small: bool = False) -> bytes | None:
    place = storage()
    try:
        return await place.get(_name(file, is_small=is_small)) if place else None
    except httpx.HTTPError as error:
        raise Problem(503, "no-storage", "The photo did not load. Try again in a moment.") from error


async def remove(context: Context, file: UUID) -> None:
    """The file itself goes once this change is saved."""
    await context.tx.run("delete from core.files where id = :id", id=file)
    await context.later("files.remove", file=str(file))


@job("files.remove")
async def _remove(_: Database, __: UUID | None, details: dict[str, str]) -> None:
    place = storage()
    if place is not None:
        for is_small in (False, True):
            await place.remove(_name(UUID(details["file"]), is_small=is_small))
