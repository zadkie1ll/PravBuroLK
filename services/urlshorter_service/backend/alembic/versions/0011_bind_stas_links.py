"""Bind existing Stanislav BotHelp links to their Telegram entry points."""
from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

LINKS = {
    "0mx8lm8": "stas127",
    "d8dfee2": "stasplus",
    "vj8b07h": "stasarest",
    "ptld28i": "stasvki",
}


def upgrade():
    connection = op.get_bind()
    for source, key in LINKS.items():
        connection.execute(sa.text(
            "UPDATE marketing_links "
            "SET bot_block_id=(SELECT id FROM bot_blocks WHERE key=:key), destination=:destination "
            "WHERE source=:source AND link_type='bot' "
            "AND EXISTS(SELECT 1 FROM bot_blocks WHERE key=:key)"
        ), {"source": source, "key": key, "destination": "https://t.me/pravburohelpBot?start=" + key})


def downgrade():
    # Keep live BotHelp links usable on application rollback.
    pass
