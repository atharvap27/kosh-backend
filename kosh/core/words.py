"""Amounts in words, for papers, messages and errors. The front end has the same in format.ts."""


def money(paise: int) -> str:
    """₹1,24,500.50, grouped the Indian way. Whole rupees go without paise."""
    rupees, rest = divmod(abs(paise), 100)
    text = str(rupees)
    head, tail = text[:-3], text[-3:]
    while head:
        head, tail = head[:-2], f"{head[-2:]},{tail}"
    return f"{'-' if paise < 0 else ''}₹{tail}{f'.{rest:02d}' if rest else ''}"
