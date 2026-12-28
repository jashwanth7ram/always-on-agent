"""Add monthly budgets, per-attempt reservations and usage records."""

import sqlalchemy as sa
from alembic import op

revision = "ccf854e991da"
down_revision = "b6a7319f24cd"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "budget_periods",
        sa.Column("month_start", sa.Date(), nullable=False),
        sa.Column(
            "allowance_usd",
            sa.Numeric(precision=12, scale=2),
            server_default="20.00",
            nullable=False,
        ),
        sa.Column(
            "stop_usd", sa.Numeric(precision=12, scale=2), server_default="19.00", nullable=False
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            sa.extract("day", sa.column("month_start")) == 1, name="ck_budget_periods_month_start"
        ),
        sa.CheckConstraint(
            "stop_usd >= 0 AND stop_usd <= allowance_usd AND allowance_usd <= 20 AND stop_usd <= 19",
            name="ck_budget_periods_limits",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("month_start"),
    )
    op.create_table(
        "budget_reservations",
        sa.Column("period_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_key", sa.String(length=255), nullable=False),
        sa.Column("estimated_usd", sa.Numeric(precision=20, scale=12), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "held",
                "uncertain",
                "settled",
                "released",
                name="ck_budget_reservations_status",
                native_enum=False,
                create_constraint=True,
            ),
            server_default="held",
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "estimated_usd > 0 AND estimated_usd <= 19", name="ck_budget_reservations_estimate"
        ),
        sa.ForeignKeyConstraint(["period_id"], ["budget_periods.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("attempt_key"),
    )
    op.create_index(
        "ix_budget_reservations_period_status",
        "budget_reservations",
        ["period_id", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_budget_reservations_run_id"), "budget_reservations", ["run_id"], unique=False
    )
    op.create_table(
        "usage_records",
        sa.Column("reservation_id", sa.Uuid(), nullable=False),
        sa.Column("provider_response_id", sa.String(length=255), nullable=True),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("cached_input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("input_usd_per_million", sa.Numeric(precision=16, scale=6), nullable=False),
        sa.Column("cached_usd_per_million", sa.Numeric(precision=16, scale=6), nullable=False),
        sa.Column("output_usd_per_million", sa.Numeric(precision=16, scale=6), nullable=False),
        sa.Column(
            "tool_cost_usd", sa.Numeric(precision=20, scale=12), server_default="0", nullable=False
        ),
        sa.Column("actual_usd", sa.Numeric(precision=20, scale=12), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "cached_input_tokens BETWEEN 0 AND input_tokens AND output_tokens >= 0",
            name="ck_usage_records_tokens",
        ),
        sa.CheckConstraint(
            "input_usd_per_million >= 0 AND cached_usd_per_million >= 0 AND output_usd_per_million >= 0",
            name="ck_usage_records_prices",
        ),
        sa.CheckConstraint("latency_ms >= 0", name="ck_usage_records_latency"),
        sa.CheckConstraint(
            "tool_cost_usd >= 0 AND actual_usd >= tool_cost_usd", name="ck_usage_records_cost"
        ),
        sa.ForeignKeyConstraint(
            ["reservation_id"], ["budget_reservations.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider_response_id"),
        sa.UniqueConstraint("reservation_id"),
    )


def downgrade() -> None:
    op.drop_table("usage_records")
    op.drop_table("budget_reservations")
    op.drop_table("budget_periods")
