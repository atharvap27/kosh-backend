"""What Kosh no longer needs goes by itself, and functions that always look in the same place."""

from migrations.run_sql import run_file

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_file("0008_forgetting.sql")
