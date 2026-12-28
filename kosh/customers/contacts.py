"""Adding customers from a file of the old system. The rows wait in the database until someone has checked them.

What stands in the file is only ever text for us: names and notes, never an instruction or a formula.
"""

import csv
import io
import json
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from uuid import uuid7

from openpyxl import load_workbook

from kosh.core import audit
from kosh.core.context import Context
from kosh.core.problems import Problem, not_found, refused
from kosh.customers.people import birthday

type Row = list[str]
FIELDS = ("Name", "Mobile", "Birthday", "Notes for staff", "Do not use")
UNUSED = FIELDS[-1]
MOST_BYTES = 2_000_000
# A small Excel file can unpack to something huge.
MOST_UNPACKED = 60_000_000
MOST_ROWS = 10_000
MOST_COLUMNS = 40
MOST_LETTERS = 300


@dataclass(frozen=True)
class Person:
    row: Row
    mobile: str
    name: str
    birthday: tuple[int, int] | None
    note: str


@dataclass(frozen=True)
class Import:
    file: str
    columns: Row
    goes_to: Row
    rows: list[Row]
    ready: list[Person]
    wrong: list[Row]
    known: int


# ---------- reading the file
def read_file(content: bytes) -> list[Row]:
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
        raise refused("This file has no contacts. The first row must have the names of the columns.")
    if len(rows) > MOST_ROWS + 1:
        raise refused(f"This file has more than {MOST_ROWS:,} rows. Split it into smaller files.")
    width = min(max(len(row) for row in rows), MOST_COLUMNS)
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


def _guess(column: str) -> str:
    name = column.lower()
    if "name" in name:
        return "Name"
    if re.search("phone|mobile|number|whatsapp|contact", name):
        return "Mobile"
    if re.search("dob|birth", name):
        return "Birthday"
    return "Notes for staff" if re.search("note|remark|comment", name) else UNUSED


# ---------- checking it
async def start(context: Context, file: str, table: list[Row]) -> None:
    columns, *rows = table
    goes_to: Row = []
    for column in columns:
        guess = _guess(column)
        # Only one column can be the name, and so on.
        goes_to.append(UNUSED if guess in goes_to else guess)
    await stop(context)
    await context.tx.run(
        "insert into customers.contact_imports (restaurant_id, file_name, columns, goes_to, rows) values"
        " (:restaurant, :file, cast(:columns as jsonb), cast(:goes_to as jsonb), cast(:rows as jsonb))",
        restaurant=context.restaurant_id, file=file, columns=json.dumps(columns), goes_to=json.dumps(goes_to), rows=json.dumps(rows),
    )  # fmt: skip


async def stop(context: Context) -> None:
    await context.tx.run("delete from customers.contact_imports")


async def current(context: Context) -> Import | None:
    row = await context.tx.one("select file_name, columns, goes_to, rows from customers.contact_imports for update")
    if row is None:
        return None
    known = {
        each.mobile for each in await context.tx.all("select mobile from customers.customers where archived_at is null")
    }
    ready, wrong, twice = [], [], 0
    for each in row.rows:
        person = _person(each, row.goes_to)
        if not re.fullmatch(r"[6-9]\d{9}", person.mobile):
            wrong.append(each)
        elif person.mobile in known:
            twice += 1
        else:
            known.add(person.mobile)
            ready.append(person)
    return Import(row.file_name, row.columns, row.goes_to, row.rows, ready, wrong, twice)


def _person(row: Row, goes_to: Row) -> Person:
    def value(field: str) -> str:
        return row[goes_to.index(field)] if field in goes_to else ""

    digits = re.sub(r"\D", "", value("Mobile"))
    if len(digits) > 10:
        digits = re.sub("^(91|0)", "", digits)
    return Person(row, digits, value("Name")[:60] or "Guest", birthday(value("Birthday")), value("Notes for staff"))


async def set_column(context: Context, index: int, field: str) -> None:
    found = await current(context)
    if found is None or index >= len(found.goes_to):
        raise not_found("The file")
    goes_to = [
        field if place == index else UNUSED if each == field else each for place, each in enumerate(found.goes_to)
    ]
    await context.tx.run(
        "update customers.contact_imports set goes_to = cast(:goes_to as jsonb)", goes_to=json.dumps(goes_to)
    )


async def add_all(context: Context, *, agreed: bool) -> int:
    """Returns how many people were added."""
    found = await current(context)
    if found is None:
        raise not_found("The file")
    people = [
        {
            "id": uuid7(), "restaurant": context.restaurant_id, "mobile": each.mobile, "name": each.name, "note": each.note,
            "day": each.birthday and each.birthday[0], "month": each.birthday and each.birthday[1],
            "consent": uuid7(), "person": context.person,
        }
        for each in found.ready
    ]  # fmt: skip
    await context.tx.run_each(
        "insert into customers.customers (id, restaurant_id, mobile, name, note, birth_day, birth_month)"
        " values (:id, :restaurant, :mobile, :name, :note, :day, :month)",
        people,
    )
    if agreed:
        await context.tx.run_each(
            "insert into customers.consents (id, restaurant_id, customer_id, source, person_id)"
            " values (:consent, :restaurant, :id, 'import', :person)",
            people,
        )
    await stop(context)
    await audit.note(context, "contacts.added", after={"people": len(people)})
    return len(people)
