"""Keys and codes. The database gets something that cannot be turned back, or, where Kosh needs the text again, an encrypted one."""

import hashlib
import hmac
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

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


NONCE = 12


def seal(text: str, *about: str) -> bytes:
    """Encrypts something that Kosh has to read again. `about` says whose it is: in another row, it cannot be opened."""
    nonce = secrets.token_bytes(NONCE)
    return nonce + AESGCM(keyed_digest("sealed")).encrypt(nonce, text.encode(), "\x1f".join(about).encode())


def unseal(sealed: bytes, *about: str) -> str | None:
    """None if it was sealed for something else, or before our secret key changed."""
    try:
        opened = AESGCM(keyed_digest("sealed")).decrypt(sealed[:NONCE], sealed[NONCE:], "\x1f".join(about).encode())
    except InvalidTag:
        return None
    return opened.decode()


def is_same(one: bytes, other: bytes) -> bool:
    return hmac.compare_digest(one, other)


def letter_code(length: int) -> str:
    return "".join(secrets.choice(CODE_CHARACTERS) for _ in range(length))


def digit_code(length: int) -> str:
    return "".join(secrets.choice("0123456789") for _ in range(length))
