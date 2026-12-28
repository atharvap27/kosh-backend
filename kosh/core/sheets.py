"""Reads the cells of an Excel or CSV file that someone chose. What stands in them is only ever text."""

import csv
import io
import zipfile
from datetime import date, datetime

from openpyxl import load_workbook

from kosh.core.problems import Problem, refused

type Row = list[str]
MOST_BYTES = 2_000_000
# A small Excel file can unpack to something huge.
MOST_UNPACKED = 60_000_000
MOST_ROWS = 10_000
MOST_COLUMNS = 40
MOST_LETTERS = 300


def read(content: bytes, what: str) -> list[Row]:
    """The first row has the names of the columns. `what` is in the other rows, such as "contacts"."""
    if len(content) > MOST_BYTES:
        raise Problem(413, "too-large", "This file is too large. Choose one of at most 2 MB.")
    if content.startswith(b"PK"):
        rows = _excel(content)
    elif content.startswith(b"\xd0\xcf\x11\xe0"):
        raise refused("This is an old Excel file. Open it in Excel and save it as .xlsx or CSV.")
    else:
        rows = _csv(content)
    rows = [row for row in rows if any(row)]
    if len(rows) < 2:
        raise refused(f"This file has no {what}. The first row must have the names of the columns.")
    if len(rows) > MOST_ROWS + 1:
        raise refused(f"This file has more than {MOST_ROWS:,} rows. Split it into smaller files.")
    # Excel files have empty cells to the right of the last column.
    width = min(max(place for row in rows for place, cell in enumerate(row, 1) if cell), MOST_COLUMNS)
    return [(row + [""] * width)[:width] for row in rows]


def _csv(content: bytes) -> list[Row]:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252", errors="replace")
    if "\0" in text:
        raise refused("Kosh cannot read this file. Choose an Excel or CSV file.")
    first = text.partition("\n")[0]
    separator = max(",;\t", key=first.count)
    try:
        return [[_tidy(cell) for cell in row] for row in csv.reader(io.StringIO(text), delimiter=separator)]
    except csv.Error:
        raise refused("Kosh cannot read this file. Choose an Excel or CSV file.") from None


def _excel(content: bytes) -> list[Row]:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as packed:
            if sum(each.file_size for each in packed.infolist()) > MOST_UNPACKED:
                raise refused("This file is too large. Save it as CSV and try again.")
        book = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
        sheet = book.worksheets[0]
        cells = sheet.iter_rows(max_row=MOST_ROWS + 2, max_col=MOST_COLUMNS, values_only=True)
        return [[_text(cell) for cell in row] for row in cells]
    except Problem:
        raise
    except Exception as error:  # The library has no error of its own for a file that is broken.
        raise refused("Kosh cannot read this file. Open it in Excel and save it again, or save it as CSV.") from error


def _text(cell: object) -> str:
    if cell is None:
        return ""
    if isinstance(cell, datetime | date):
        return f"{cell.day} {cell:%B}"
    if isinstance(cell, float) and cell.is_integer():
        # Excel takes a mobile number for a number.
        return str(int(cell))
    return _tidy(str(cell))


def _tidy(text: str) -> str:
    return " ".join(text.split())[:MOST_LETTERS]
