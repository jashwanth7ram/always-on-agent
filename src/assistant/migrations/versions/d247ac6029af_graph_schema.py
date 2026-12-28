"""Reserve a private schema for LangGraph's checkpoint tables."""

import sqlalchemy as sa
from alembic import op

revision = "d247ac6029af"
down_revision = "ccf854e991da"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA agent_graph")
    op.create_index(
        "uq_events_active_chat",
        "events",
        ["event_type"],
        unique=True,
        postgresql_where=sa.text("event_type = 'chat_message' AND status = 'processing'"),
    )


def downgrade() -> None:
    # Refuse to discard saved checkpoints on a downgrade.
    op.execute("DROP SCHEMA agent_graph RESTRICT")
    op.drop_index("uq_events_active_chat", table_name="events")
