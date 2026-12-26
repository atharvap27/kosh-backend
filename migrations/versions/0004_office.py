"""The Back office: refunds and voids of bills, owners as people, customers, photos, printers and settings."""

from migrations.run_sql import run_file

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for part in ("credit_notes", "owners", "office"):
        run_file(f"0004_{part}.sql")
