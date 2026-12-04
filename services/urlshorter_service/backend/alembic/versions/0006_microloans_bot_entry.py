"""Add the microloan protection entry to marketing link destinations."""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().execute(sa.text(
        "INSERT INTO bot_blocks (key, title, is_active) "
        "VALUES ('microloans', 'Защита от микрозаймов', true) "
        "ON CONFLICT (key) DO UPDATE SET title = EXCLUDED.title, is_active = true"
    ))


def downgrade() -> None:
    # Keep the dictionary row because existing links can reference it.
    pass
