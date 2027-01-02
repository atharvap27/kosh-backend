"""Guests who wait at the door for a table."""

from migrations.run_sql import run_file

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_file("0014_waiting_groups.sql")
    run_file("0014_forgetting.sql")
