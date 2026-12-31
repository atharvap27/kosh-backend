"""A manager agrees on their own screen, and Kosh thinks for itself."""

from migrations.run_sql import run_file

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_file("0012_ask_a_manager.sql")
    run_file("0012_thinking.sql")
    run_file("0012_invitations.sql")
    run_file("0012_recipes.sql")
    run_file("0012_promotion_chats.sql")
    run_file("0012_pictures.sql")
    run_file("0012_instagram.sql")
    run_file("0012_pickup_pages.sql")
    run_file("0012_forgetting.sql")
