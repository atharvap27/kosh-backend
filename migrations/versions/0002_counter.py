"""Orders, kitchen tickets, bills, payments, cash and customers."""

from migrations.run_sql import run_file

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for part in ("core", "customers", "orders", "kitchen", "billing", "payments", "cash", "printing"):
        run_file(f"0002_{part}.sql")
