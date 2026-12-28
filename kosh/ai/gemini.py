"""Google's own package for Gemini. It is large, so it is loaded only when someone needs it."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import import_module
from typing import Any

from kosh.settings import get_settings

MOST_TOKENS_OUT = 20_000
# Another address than Google's. Only the tests use one.
address: str | None = None


@dataclass(frozen=True)
class File:
    content: bytes
    content_type: str


@dataclass(frozen=True)
class Said:
    text: str
    tokens_in: int
    tokens_out: int


class Busy(Exception):
    """No answer in time, too many requests, or trouble at Google. It may work a little later."""


class UsedUp(Exception):
    """The key has reached Google's limit for the day. Asking again helps only after midnight in California."""


class NotAccepted(Exception):
    """Google said no, for example to the key. Asking again does not help."""


async def say(
    instructions: str, text: str, files: Sequence[File], shape: dict[str, Any], thinking: str, seconds: int
) -> Said:
    settings = get_settings()
    if settings.gemini_key is None:
        raise NotAccepted("no key")
    genai: Any = await asyncio.to_thread(import_module, "google.genai")
    http: Any = await asyncio.to_thread(import_module, "httpx2")
    types = genai.types
    client = genai.Client(
        api_key=settings.gemini_key.get_secret_value(),
        http_options=types.HttpOptions(base_url=address, timeout=seconds * 1000),
    )
    parts = [types.Part.from_bytes(data=file.content, mime_type=file.content_type) for file in files]
    try:
        async with asyncio.timeout(seconds):
            answer = await client.aio.models.generate_content(
                model=settings.gemini_model,
                contents=[*parts, text],
                config=types.GenerateContentConfig(
                    system_instruction=instructions,
                    response_mime_type="application/json",
                    response_json_schema=shape,
                    thinking_config=types.ThinkingConfig(thinking_level=thinking),
                    max_output_tokens=MOST_TOKENS_OUT,
                ),
            )
    except genai.errors.APIError as error:
        # Only the code. The message could repeat what we sent.
        reason = f"{error.code} {error.status}"
        if error.code == 429 and "PerDay" in str(error.details):
            raise UsedUp(reason) from None
        raise (Busy if error.code == 429 or error.code >= 500 else NotAccepted)(reason) from None
    except (TimeoutError, http.HTTPError) as error:
        raise Busy(type(error).__name__) from None
    finally:
        await client.aio.aclose()
    used = answer.usage_metadata
    tokens_out = (used.candidates_token_count or 0) + (used.thoughts_token_count or 0) if used else 0
    return Said(answer.text or "", (used.prompt_token_count or 0) if used else 0, tokens_out)
