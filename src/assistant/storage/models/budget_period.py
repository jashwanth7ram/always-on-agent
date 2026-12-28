from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, Numeric, extract
from sqlalchemy.orm import Mapped, mapped_column, relationship

from assistant.storage.base import Base
from assistant.storage.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from assistant.storage.models.budget_reservation import BudgetReservation


class BudgetPeriod(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One shared monthly budget for all workers."""

    __tablename__ = "budget_periods"

    month_start: Mapped[date] = mapped_column(unique=True)
    allowance_usd: Mapped[Decimal] = mapped_column(Numeric(12, 2), server_default="20.00")
    # Leave a buffer for charges the provider reports late.
    stop_usd: Mapped[Decimal] = mapped_column(Numeric(12, 2), server_default="19.00")

    reservations: Mapped[list[BudgetReservation]] = relationship(
        back_populates="period", lazy="raise", passive_deletes="all"
    )

    __table_args__ = (
        CheckConstraint(extract("day", month_start) == 1, name="ck_budget_periods_month_start"),
        CheckConstraint(
            "stop_usd >= 0 AND stop_usd <= allowance_usd AND allowance_usd <= 20 AND stop_usd <= 19",
            name="ck_budget_periods_limits",
        ),
    )
