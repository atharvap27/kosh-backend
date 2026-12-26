"""Draws on a strip of receipt paper and gives a PDF. It knows nothing about bills."""

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

import segno
from fpdf import FPDF

FONTS = Path(__file__).with_name("fonts")
MARGIN = 4.0
SMALL = "58 mm"
NORMAL, LARGE, HUGE = 9.0, 13.0, 20.0
# Lines are this much higher than their letters. Points to millimetres is 0.353.
SPACED = 0.353 * 1.3


class Paper:
    """One slip after the other, each on a page of its own."""

    def __init__(self, width: float) -> None:
        self._pdf = FPDF(unit="mm")
        self._pdf.set_margins(MARGIN, MARGIN)
        self._pdf.set_auto_page_break(False)
        self._pdf.add_font("Anek", "", FONTS / "Anek-Regular.ttf")
        self._pdf.add_font("Anek", "B", FONTS / "Anek-Bold.ttf")
        # Hindi letters join and move, so they need more than a list of shapes.
        self._pdf.set_text_shaping(True)
        self._whole = width
        self.width = width - 2 * MARGIN

    def next_slip(self, height: float) -> None:
        self._pdf.add_page(format=(self._whole, height))

    def text(self, words: str, *, size: float = NORMAL, bold: bool = False, align: Literal["L", "C"] = "L") -> None:
        if words:
            self._use(size, bold)
            self._pdf.multi_cell(self.width, size * SPACED, words, align=align, new_x="LMARGIN", new_y="NEXT")

    def pair(self, left: str, right: str, *, size: float = NORMAL, bold: bool = False, indent: float = 0) -> None:
        """Words on the left, which may take several lines, and a figure on the right."""
        self._use(size, bold)
        pdf, own = self._pdf, self._pdf.get_string_width(right) + 3
        top = pdf.get_y()
        pdf.set_x(MARGIN + indent)
        pdf.multi_cell(self.width - own - indent, size * SPACED, left, align="L", new_x="LMARGIN", new_y="NEXT")
        bottom = pdf.get_y()
        pdf.set_xy(MARGIN + self.width - own, top)
        pdf.cell(own, size * SPACED, right, align="R")
        pdf.set_xy(MARGIN, bottom)

    def rule(self) -> None:
        y = self._pdf.get_y() + 1.5
        self._pdf.set_dash_pattern(dash=1, gap=1)
        self._pdf.line(MARGIN, y, MARGIN + self.width, y)
        self._pdf.set_y(y + 1.5)

    def space(self, height: float = 2) -> None:
        self._pdf.set_y(self._pdf.get_y() + height)

    def qr_code(self, words: str, size: float) -> None:
        rows = [list(row) for row in segno.make(words, error="m").matrix]
        side, left, top = size / len(rows), MARGIN + (self.width - size) / 2, self._pdf.get_y()
        for y, row in enumerate(rows):
            for x, is_dark in enumerate(row):
                if is_dark:
                    self._pdf.rect(left + x * side, top + y * side, side, side, style="F")
        self._pdf.set_y(top + size + 1)

    def _use(self, size: float, bold: bool) -> None:
        self._pdf.set_font("Anek", "B" if bold else "", size)

    @property
    def used(self) -> float:
        return float(self._pdf.get_y()) + MARGIN

    def file(self) -> bytes:
        return bytes(self._pdf.output())


def printed(paper: str, slips: Sequence[Callable[[Paper], None]]) -> bytes:
    """Draws each slip twice: first on an endless strip to see how long it gets, then on a page of that length."""
    width = 58.0 if paper == SMALL else 80.0
    strip, pages = Paper(width), Paper(width)
    for draw in slips:
        strip.next_slip(5000)
        draw(strip)
        pages.next_slip(max(strip.used, 40))
        draw(pages)
    return pages.file()
