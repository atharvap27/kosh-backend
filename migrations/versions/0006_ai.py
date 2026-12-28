"""What Gemini does: reading menus, answering the owner's questions, ideas and offers."""

from migrations.run_sql import run_file

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for part in ("ai", "menu_imports", "offers"):
        run_file(f"0006_{part}.sql")
