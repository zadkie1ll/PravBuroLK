"""Correlate redirect clicks with durable Telegram starts."""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("marketing_clicks", sa.Column("tracking_token", sa.String(32), nullable=True))
    op.create_index("uq_marketing_click_token", "marketing_clicks", ["tracking_token"], unique=True)
    op.create_table("bot_start_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("bot_id", sa.BigInteger(), nullable=False),
        sa.Column("visitor_key", sa.String(36), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("raw_payload", sa.Text(), nullable=False),
        sa.Column("attribution", sa.JSON(), nullable=False),
        sa.Column("is_new_user", sa.Boolean(), nullable=False),
        sa.Column("click_id", sa.Integer(), sa.ForeignKey("marketing_clicks.id", ondelete="SET NULL")),
    )
    op.create_index("ix_bot_starts_click_time", "bot_start_events", ["click_id", "occurred_at"])
    op.create_index("ix_bot_starts_time", "bot_start_events", ["occurred_at"])
    op.create_table("bot_start_tracking",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tracking_since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("pending_events", sa.Integer(), nullable=False),
    )


def downgrade():
    op.drop_table("bot_start_tracking")
    op.drop_table("bot_start_events")
    op.drop_index("uq_marketing_click_token", table_name="marketing_clicks")
    op.drop_column("marketing_clicks", "tracking_token")
