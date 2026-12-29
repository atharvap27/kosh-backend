"""Tips for captains, and what guests say after they paid."""

from migrations.run_sql import run_file

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_file("0009_tips_and_feedback.sql")
