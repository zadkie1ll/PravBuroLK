"""Add the payment reduction guide destination."""
from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().execute(sa.text(
        "INSERT INTO bot_blocks (key, title, is_active) "
        "VALUES ('paymentguide', '4 способа снизить платёж', true) "
        "ON CONFLICT (key) DO UPDATE SET title=EXCLUDED.title, is_active=true"
    ))


def downgrade():
    # Existing marketing links may still refer to the entry.
    pass
