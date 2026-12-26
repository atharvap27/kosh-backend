"""Restaurants, people, devices, menu and tables."""

from migrations.run_sql import run_file

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    for part in ("core", "restaurants", "identity", "menu", "floor"):
        run_file(f"0001_{part}.sql")
