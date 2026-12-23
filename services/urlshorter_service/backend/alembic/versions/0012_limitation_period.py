"""Add SROK advertising entries for both Instagram accounts."""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    for key, title in [("srok", "Instagram ПБ: СРОК"), ("stassrok", "Станислав: СРОК")]:
        op.get_bind().execute(sa.text(
            "INSERT INTO bot_blocks (key,title,is_active) VALUES (:key,:title,true) "
            "ON CONFLICT (key) DO UPDATE SET title=EXCLUDED.title,is_active=true"
        ), {"key": key, "title": title})


def downgrade():
    # Keep destinations that may already be referenced by marketing links.
    pass
