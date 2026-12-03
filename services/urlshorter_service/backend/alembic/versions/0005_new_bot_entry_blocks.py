"""Add new Telegram bot entry blocks to the marketing dictionary."""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

BLOCKS = [
    ("consultation", "Консультация"),
    ("referral", "Реферальная программа"),
    ("bailiffspack", "Набор против приставов"),
    ("collectorspack", "Набор против коллекторов"),
    ("mfcpack", "МФЦ"),
    ("lawyerchecklist", "Вопросы юристу"),
]


def upgrade() -> None:
    statement = sa.text(
        "INSERT INTO bot_blocks (key, title, is_active) VALUES (:key, :title, true) "
        "ON CONFLICT (key) DO UPDATE SET title = EXCLUDED.title, is_active = true"
    )
    for key, title in BLOCKS:
        op.get_bind().execute(statement, {"key": key, "title": title})


def downgrade() -> None:
    # Keep reference rows because existing marketing links can use their IDs.
    pass
