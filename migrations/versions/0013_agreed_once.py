"""One yes of a manager is enough when a dish comes off a printed bill."""

from migrations.run_sql import run_file

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_file("0013_agreed_once.sql")
