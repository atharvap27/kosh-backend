"""Keys and codes. The database only ever gets something that cannot be turned back."""

import hashlib
import hmac
import secrets

from kosh.settings import get_settings

# Without letters and digits that look alike.
CODE_CHARACTERS = "ACDEFGHJKLMNPQRTUVWXY34679"


def new_key() -> str:
    """A long random key for a device or a signed-in browser."""
    return secrets.token_urlsafe(32)


def digest(key: str) -> bytes:
    """For long random keys, which nobody can guess from their hash."""
    return hashlib.sha256(key.encode()).digest()


def keyed_digest(*parts: str) -> bytes:
    """For short values, such as a 6-digit code. Useless without our secret key."""
    secret = get_settings().secret_key.get_secret_value().encode()
    return hmac.digest(secret, "\x1f".join(parts).encode(), "sha256")


def is_same(one: bytes, other: bytes) -> bool:
    return hmac.compare_digest(one, other)


def letter_code(length: int) -> str:
    return "".join(secrets.choice(CODE_CHARACTERS) for _ in range(length))


def digit_code(length: int) -> str:
    return "".join(secrets.choice("0123456789") for _ in range(length))
