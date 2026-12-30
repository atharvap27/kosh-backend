"""Own Razorpay accounts, the Google review link, where salaries go, and how they were paid."""

from migrations.run_sql import run_file

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_file("0011_own_accounts.sql")
