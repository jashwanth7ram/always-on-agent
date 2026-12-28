from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Index, Numeric, String
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from assistant.storage.base import Base
from assistant.storage.enums import ReservationStatus
from assistant.storage.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from assistant.storage.models.budget_period import BudgetPeriod
    from assistant.storage.models.run import Run
    from assistant.storage.models.usage_record import UsageRecord


class BudgetReservation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Estimated cost held for one API attempt."""

    __tablename__ = "budget_reservations"

    period_id: Mapped[UUID] = mapped_column(ForeignKey("budget_periods.id", ondelete="RESTRICT"))
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id", ondelete="RESTRICT"), index=True)
    # Reuse this key on a duplicate write. A new paid attempt gets a new key.
    attempt_key: Mapped[str] = mapped_column(String(255), unique=True)
    estimated_usd: Mapped[Decimal] = mapped_column(Numeric(20, 12))
    # UNCERTAIN still counts against the budget until the charge is known.
    status: Mapped[ReservationStatus] = mapped_column(
        SAEnum(
            ReservationStatus,
            values_callable=lambda cls: [item.value for item in cls],
            native_enum=False,
            validate_strings=True,
            create_constraint=True,
            name="ck_budget_reservations_status",
        ),
        server_default=ReservationStatus.HELD.value,
    )

    period: Mapped[BudgetPeriod] = relationship(back_populates="reservations", lazy="raise")
    run: Mapped[Run] = relationship(back_populates="reservations", lazy="raise")
    usage: Mapped[UsageRecord | None] = relationship(
        back_populates="reservation", lazy="raise", passive_deletes="all"
    )

    __table_args__ = (
        CheckConstraint(
            "estimated_usd > 0 AND estimated_usd <= 19", name="ck_budget_reservations_estimate"
        ),
        Index("ix_budget_reservations_period_status", "period_id", "status"),
    )
