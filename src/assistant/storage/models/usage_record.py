from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from assistant.storage.base import Base
from assistant.storage.mixins import UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from assistant.storage.models.budget_reservation import BudgetReservation


class UsageRecord(UUIDPrimaryKeyMixin, Base):
    """Actual usage reported for one API attempt."""

    __tablename__ = "usage_records"

    reservation_id: Mapped[UUID] = mapped_column(
        ForeignKey("budget_reservations.id", ondelete="RESTRICT"), unique=True
    )
    provider_response_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    model: Mapped[str] = mapped_column(String(100))
    # Input tokens include the cached portion.
    input_tokens: Mapped[int]
    cached_input_tokens: Mapped[int] = mapped_column(server_default="0")
    output_tokens: Mapped[int]
    latency_ms: Mapped[int]

    # Keep the original prices even if the provider changes them later.
    input_usd_per_million: Mapped[Decimal] = mapped_column(Numeric(16, 6))
    cached_usd_per_million: Mapped[Decimal] = mapped_column(Numeric(16, 6))
    output_usd_per_million: Mapped[Decimal] = mapped_column(Numeric(16, 6))
    tool_cost_usd: Mapped[Decimal] = mapped_column(Numeric(20, 12), server_default="0")
    actual_usd: Mapped[Decimal] = mapped_column(Numeric(20, 12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    reservation: Mapped[BudgetReservation] = relationship(back_populates="usage", lazy="raise")

    __table_args__ = (
        CheckConstraint(
            "cached_input_tokens BETWEEN 0 AND input_tokens AND output_tokens >= 0",
            name="ck_usage_records_tokens",
        ),
        CheckConstraint("latency_ms >= 0", name="ck_usage_records_latency"),
        CheckConstraint(
            "input_usd_per_million >= 0 AND cached_usd_per_million >= 0 AND output_usd_per_million >= 0",
            name="ck_usage_records_prices",
        ),
        CheckConstraint(
            "tool_cost_usd >= 0 AND actual_usd >= tool_cost_usd", name="ck_usage_records_cost"
        ),
    )
