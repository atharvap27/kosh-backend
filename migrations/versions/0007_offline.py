"""Work that a till did without a connection: when it happened, what could not be read, and bills that came late."""

from migrations.run_sql import run_file

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_file("0007_offline.sql")
