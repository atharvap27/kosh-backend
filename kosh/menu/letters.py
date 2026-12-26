"""Letter codes of dishes, such as PTM for Paneer Tikka Masala. The front end has the same rule in dishLetters.ts."""

import re
from collections.abc import Collection

MOST_LETTERS = 6


def letters_for(name: str, taken: Collection[str]) -> str:
    """The first letter of each word. If another dish has that already, more letters of the last word follow."""
    words = [word for each in name.split() if (word := re.sub(r"[^A-Z]", "", each.upper()))]
    if not words:
        return ""
    *first, last = words
    start = "".join(word[0] for word in first)
    # A single letter would be found too often.
    for length in range(1 if start else 3, len(last) + 1):
        letters = (start + last[:length])[:MOST_LETTERS]
        if letters not in taken:
            return letters
    return ""
