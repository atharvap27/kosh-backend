"""Checks what Gemini wrote: every number in a sentence must come from what our own code found."""

import re
from collections.abc import Iterable

from kosh.assistant.privacy import HIDDEN

_DEVANAGARI = str.maketrans("०१२३४५६७८९", "0123456789")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
# Amounts in words cannot be compared, so they are not allowed at all.
_IN_WORDS = re.compile(
    r"(?i)\b(lakhs?|lacs?|crores?|karod|hazaa?r|thousand|hundred|million|dozens?|half|halved|double[ds]?|twice|triple[ds]?|dugn[ai]|aadh[ai]|quarter)\b|लाख|करोड़|हज़ार|हजार|सौ\s|दोगुन|दुगुन|आधा|आधी"
)

HINDI_LETTERS = re.compile(r"[ऀ-ॿ]")
# Something else stands where the ₹ belongs. Gemini breaks the sign now and then.
_BROKEN_AMOUNT = re.compile(r"[^\s₹*(\-–—\d,.]\d{1,3}(?:,\d{2,3})+")


def numbers_in(text: str) -> set[float]:
    plain = HIDDEN.sub(" ", text).translate(_DEVANAGARI)
    return {float(found.replace(",", "")) for found in _NUMBER.findall(plain)}


def is_true_to(text: str, sources: Iterable[str]) -> bool:
    """Whether a sentence has only numbers that are in the sources too."""
    joined = "\n".join(sources)
    if any(found[0] not in joined for found in _BROKEN_AMOUNT.finditer(text)):
        return False
    allowed = numbers_in(joined)
    # "₹1,234.50" may become "₹1,235", never the other way round.
    allowed |= {float(int(number + 0.5)) for number in allowed}
    words = {found[0].lower() for found in _IN_WORDS.finditer(joined)}
    return numbers_in(text) <= allowed and all(found[0].lower() in words for found in _IN_WORDS.finditer(text))
