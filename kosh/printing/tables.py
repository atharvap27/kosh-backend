"""Tables on A4 pages, for reports and exports that someone prints or sends on."""

from collections.abc import Sequence
from typing import NamedTuple

from fpdf import FPDF

from kosh.printing.paper import FONTS

MARGIN, SIZE, HEIGHT = 14.0, 8.5, 5.6
INK, LINES = (58, 24, 8), (222, 205, 190)


class Table(NamedTuple):
    name: str
    # A ">" in front means aligned to the right.
    columns: Sequence[str]
    rows: Sequence[Sequence[str]]


class _Pages(FPDF):
    def __init__(self, title: str, subtitle: str) -> None:
        super().__init__(orientation="L", unit="mm", format="A4")
        self.words = title, subtitle
        self.set_margins(MARGIN, MARGIN)
        self.set_auto_page_break(True, MARGIN)
        self.add_font("Anek", "", FONTS / "Anek-Regular.ttf")
        self.add_font("Anek", "B", FONTS / "Anek-Bold.ttf")
        self.set_text_color(*INK)
        self.set_draw_color(*LINES)

    def header(self) -> None:
        title, subtitle = self.words
        self.set_font("Anek", "B", 15)
        self.cell(0, 8, title, new_x="LMARGIN", new_y="NEXT")
        self.set_font("Anek", "", 9.5)
        self.multi_cell(0, 5, subtitle, new_x="LMARGIN", new_y="NEXT")
        self.ln(3)

    def footer(self) -> None:
        self.set_y(-MARGIN + 3)
        self.set_font("Anek", "", 8)
        self.cell(0, 5, f"Page {self.page_no()} of {{nb}}", align="R")


def tables(title: str, subtitle: str, content: Sequence[Table]) -> bytes:
    pages = _Pages(title, subtitle)
    pages.add_page()
    for table in content:
        _draw(pages, table)
    return bytes(pages.output())


def _draw(pages: _Pages, table: Table) -> None:
    pages.set_font("Anek", "", SIZE)
    names = [column.removeprefix(">") for column in table.columns]
    aligned = ["R" if column.startswith(">") else "L" for column in table.columns]
    # Measuring every line of a long table takes longer than drawing it, so only the longest text of a column counts.
    longest = [max([name, *(row[index] for row in table.rows)], key=len) for index, name in enumerate(names)]
    wanted = [min(pages.get_string_width(text) * 1.12 + 5, 90) for text in longest]
    scale = min(1, pages.epw / sum(wanted))
    widths = [width * scale for width in wanted]

    def line(cells: Sequence[str], style: str) -> None:
        pages.set_font("Anek", style, SIZE)
        for text, width, align in zip(cells, widths, aligned, strict=True):
            pages.cell(width, HEIGHT, _fitted(pages, text, width - 2), align=align, border="B")
        pages.ln()

    if pages.will_page_break(4 * HEIGHT):
        pages.add_page()
    pages.set_font("Anek", "B", 11)
    pages.cell(0, 7, table.name, new_x="LMARGIN", new_y="NEXT")
    line(names, "B")
    for row in table.rows:
        if pages.will_page_break(HEIGHT):
            pages.add_page()
            line(names, "B")
        line(row, "")
    pages.ln(5)


def _fitted(pages: _Pages, text: str, width: float) -> str:
    """Cut short so that it stays inside its column."""
    if pages.get_string_width(text) <= width:
        return text
    while text and pages.get_string_width(f"{text}…") > width:
        text = text[:-1]
    return f"{text}…"
