"""Runs a whole SQL file inside Alembic's transaction."""

from pathlib import Path
from typing import Any

from alembic import op
from sqlalchemy.util import await_only

FOLDER = Path(__file__).parent / "sql"


def run_file(name: str) -> None:
    connection = op.get_bind()
    connection.exec_driver_sql("select 1")  # Makes sure that the transaction has begun.
    raw: Any = connection.connection.driver_connection
    await_only(raw.execute((FOLDER / name).read_text(encoding="utf-8")))
