"""Add Stanislav account destinations without modifying PB links."""
from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

FLOWS = [("stas127", "Станислав: 127"), ("stasplus", "Станислав: плюс"),
         ("stasarest", "Станислав: АРЕСТ"), ("stasvki", "Станислав: ВКИ")]


def upgrade():
    for key, title in FLOWS:
        op.get_bind().execute(sa.text(
            "INSERT INTO bot_blocks (key,title,is_active) VALUES (:key,:title,true) "
            "ON CONFLICT (key) DO UPDATE SET title=EXCLUDED.title,is_active=true"
        ), {"key": key, "title": title})


def downgrade():
    # Existing links may reference these entries.
    pass
