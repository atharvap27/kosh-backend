"""The rest of the Back office: stock with recipes and suppliers, staff with roster and pay, and offers."""

from migrations.run_sql import run_file

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for part in ("stock", "staff", "promote"):
        run_file(f"0005_{part}.sql")
