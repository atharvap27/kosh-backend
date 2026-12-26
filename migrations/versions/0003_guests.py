"""Guests: visits at a table, orders from phones, waiter calls and refunds."""

from migrations.run_sql import run_file

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for part in ("guests", "refunds"):
        run_file(f"0003_{part}.sql")
