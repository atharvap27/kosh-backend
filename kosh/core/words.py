"""Amounts in words, for papers, messages and errors. The front end has the same in format.ts."""


def money(paise: int) -> str:
    """₹1,24,500.50, grouped the Indian way. Whole rupees go without paise."""
    rupees, rest = divmod(abs(paise), 100)
    text = str(rupees)
    head, tail = text[:-3], text[-3:]
    while head:
        head, tail = head[:-2], f"{head[-2:]},{tail}"
    return f"{'-' if paise < 0 else ''}₹{tail}{f'.{rest:02d}' if rest else ''}"


def estimate(paise: float) -> int:
    """A guess or an average must not look exact: whole rupees, and whole hundreds from ₹1,000."""
    step = 10_000 if paise >= 100_000 else 100
    return round(paise / step) * step


def whole_rupees(paise: float) -> int:
    """For averages, and for what Kosh works out from recipes or monthly pay."""
    return round(paise / 100) * 100


def amount_of(quantity: int, unit: str) -> str:
    """ "6.5 kg", from thousandths."""
    return f"{quantity / 1000:,.3f}".rstrip("0").rstrip(".") + f" {unit}"
