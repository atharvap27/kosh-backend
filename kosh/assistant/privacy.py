"""Hides customers from Gemini. It gets "[customer-1]", and the real name goes back in only on our own server."""

import re
from collections.abc import Iterable, Mapping, Sequence
from uuid import UUID

HIDDEN = re.compile(r"\[(?:customer|amount)-\d+\]")


class Hidden:
    """Names and amounts that Gemini may talk about but not see."""

    def __init__(self) -> None:
        self.real: dict[str, str] = {}
        self.customers: dict[str, UUID] = {}

    def customer(self, customer: UUID, name: str) -> str:
        for known, own in self.customers.items():
            if own == customer:
                return known
        mark = f"[customer-{len(self.customers) + 1}]"
        self.customers[mark], self.real[mark] = customer, name
        return mark

    def amount(self, text: str) -> str:
        mark = f"[amount-{len(self.real) - len(self.customers) + 1}]"
        self.real[mark] = text
        return mark

    def show(self, text: str) -> str:
        return HIDDEN.sub(lambda found: self.real.get(found[0], found[0]), text)


def hide_customers(text: str, customers: Sequence[tuple[UUID, str]], known_words: Iterable[str], hidden: Hidden) -> str:
    """Full names in any spelling of capitals, and single names if they are written like a name and mean nothing else here."""
    for customer, name in sorted(customers, key=lambda each: -len(each[1])):
        if len(name.split()) > 1:
            text = re.sub(
                rf"(?i)\b{re.escape(name)}\b", hidden.customer(customer, name) if _in(name, text) else name, text
            )
    others = {word.lower() for each in known_words for word in each.split()}
    single = _single_names(customers)
    for word in re.findall(r"\b[A-Z][a-z]{2,}\b", HIDDEN.sub("", text)):
        if word.lower() in single and word.lower() not in others:
            customer, name = single[word.lower()]
            text = re.sub(rf"\b{word}\b", hidden.customer(customer, name), text)
    return text


def _in(name: str, text: str) -> bool:
    return re.search(rf"(?i)\b{re.escape(name)}\b", text) is not None


def _single_names(customers: Sequence[tuple[UUID, str]]) -> Mapping[str, tuple[UUID, str]]:
    return {word.lower(): (customer, name) for customer, name in reversed(customers) for word in name.split()}
