"""Every rating is public, and the owner may hide insults and private details."""

from migrations.run_sql import run_file

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_file("0010_public_ratings.sql")
