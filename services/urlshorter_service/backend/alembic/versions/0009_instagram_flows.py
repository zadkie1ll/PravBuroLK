"""Route existing BotHelp short links to their Telegram flows."""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

FLOWS = [
    ("flow127", "Instagram: 127", "cztvt1h"),
    ("plus", "Instagram: плюс", "l348rzf"),
    ("arest", "Instagram: АРЕСТ", "ddn7o7h"),
    ("vki", "Instagram: ВКИ", "m1z2uf0"),
    ("childrenpack", "Защита детских пособий", None),
]


def upgrade():
    connection = op.get_bind()
    for key, title, source in FLOWS:
        connection.execute(sa.text(
            "INSERT INTO bot_blocks (key,title,is_active) VALUES (:key,:title,true) "
            "ON CONFLICT (key) DO UPDATE SET title=EXCLUDED.title,is_active=true"
        ), {"key": key, "title": title})
        if source:
            connection.execute(sa.text(
                "UPDATE marketing_links SET bot_block_id=(SELECT id FROM bot_blocks WHERE key=:key), "
                "destination=:destination WHERE source=:source AND link_type='bot'"
            ), {"key": key, "source": source, "destination": "https://t.me/pravburohelpBot?start="+key})


def downgrade():
    # Preserve dictionary entries and routes referenced by live short links.
    pass
