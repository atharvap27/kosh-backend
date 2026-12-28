"""How a bill adds up. All money is whole paise and rates are hundredths of a percent, so nothing is ever a float.

The front end's `billing.ts` works out the same. `tests/bill-cases.json` holds both to it.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

HUNDRED_PERCENT = 10_000


@dataclass(frozen=True)
class Priced:
    """What the sums need to know about one line."""

    unit_price: int
    quantity: int
    gst: int

    @property
    def amount(self) -> int:
        return self.unit_price * self.quantity


@dataclass(frozen=True)
class Rules:
    """How the total is made. An order keeps the rules that it started with."""

    rounding: Literal["nearest", "down"] = "nearest"
    service_charge: int = 0
    # GST on the service charge. 0 where the restaurant may not charge GST.
    service_gst: int = 500
    points_for_rupee: int = 4


@dataclass(frozen=True)
class TaxPart:
    rate: int
    taxable: int
    # CGST and SGST each get this much.
    half: int


@dataclass(frozen=True)
class Totals:
    subtotal: int
    discount: int
    points: int
    service_charge: int
    online_charge: int
    taxable: int
    taxes: tuple[TaxPart, ...]
    half_tax: int
    round_off: int
    total: int

    @property
    def adds_up(self) -> bool:
        """Totals from the paper of a till may be different, but not wrong in themselves."""
        dishes = self.subtotal - self.discount - self.points + self.service_charge + self.online_charge
        taxes = sum(part.half for part in self.taxes)
        return (dishes, taxes) == (self.taxable, self.half_tax) and dishes + 2 * taxes + self.round_off == self.total


def divided(number: int, by: int) -> int:
    """To the nearest whole number. A half goes up."""
    return (2 * number + by) // (2 * by)


def discount_amount(kind: str | None, value: int | None, subtotal: int) -> int:
    if not kind or not value:
        return 0
    amount = divided(subtotal * value, HUNDRED_PERCENT) if kind == "percent" else value
    return min(amount, subtotal)


def points_value(points: int, points_for_rupee: int) -> int:
    return points * 100 // points_for_rupee


def totals(
    lines: Sequence[Priced],
    rules: Rules,
    *,
    discount_kind: str | None = None,
    discount_value: int | None = None,
    points_used: int = 0,
    online_charge: int = 0,
) -> Totals:
    subtotal = sum(line.amount for line in lines)
    discount = discount_amount(discount_kind, discount_value, subtotal)
    points = min(points_value(points_used, rules.points_for_rupee), subtotal - discount)
    service = divided((subtotal - discount - points) * rules.service_charge, HUNDRED_PERCENT)
    dishes = subtotal - discount - points + online_charge
    taxes = _taxes(lines, subtotal, dishes, service, rules.service_gst)
    half_tax = sum(part.half for part in taxes)
    exact = dishes + service + half_tax * 2
    total = (exact // 100 if rules.rounding == "down" else divided(exact, 100)) * 100
    return Totals(
        subtotal, discount, points, service, online_charge, dishes + service, taxes, half_tax, total - exact, total
    )


def _taxes(lines: Sequence[Priced], subtotal: int, dishes: int, service: int, service_gst: int) -> tuple[TaxPart, ...]:
    """Each rate gets its share of what was taken off the dishes. The service charge has a rate of its own."""
    taxable: dict[int, int] = {}
    rates = sorted({line.gst for line in lines})
    left = dishes
    for rate in rates:
        own = sum(line.amount for line in lines if line.gst == rate)
        taxable[rate] = left if rate == rates[-1] else divided(dishes * own, subtotal or 1)
        left -= taxable[rate]
    if service:
        taxable[service_gst] = taxable.get(service_gst, 0) + service
    return tuple(
        TaxPart(rate, amount, divided(amount * rate, 2 * HUNDRED_PERCENT))
        for rate, amount in sorted(taxable.items())
        if rate > 0
    )


def share_discount(value: int, subtotals: Sequence[int]) -> list[int]:
    """Shares a rupee discount between split bills by their size, in whole rupees."""
    whole, left, shares = sum(subtotals), value, []
    for index, subtotal in enumerate(subtotals):
        share = left if index == len(subtotals) - 1 else divided(value * subtotal, (whole or 1) * 100) * 100
        left -= share
        shares.append(share)
    return shares
