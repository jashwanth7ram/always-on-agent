from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from assistant.storage.base import Base
from assistant.storage.enums import RunStatus
from assistant.storage.mixins import UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from assistant.storage.models.budget_reservation import BudgetReservation
    from assistant.storage.models.event import Event
    from assistant.storage.models.outbox import Outbox


class Run(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "runs"

    event_id: Mapped[UUID] = mapped_column(
        ForeignKey("events.id", ondelete="RESTRICT"),
        nullable=False,
    )
    run_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )
    status: Mapped[RunStatus] = mapped_column(
        SAEnum(
            RunStatus,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            name="ck_runs_status",
            length=30,
        ),
        nullable=False,
        default=RunStatus.RUNNING,
        server_default=RunStatus.RUNNING.value,
    )
    attempt_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    result: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True),
        nullable=True,
    )
    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    event: Mapped[Event] = relationship(
        "Event",
        back_populates="runs",
        lazy="raise",
    )
    outbox_messages: Mapped[list[Outbox]] = relationship(
        back_populates="run", lazy="raise", passive_deletes="all"
    )

    reservations: Mapped[list[BudgetReservation]] = relationship(
        back_populates="run", lazy="raise", passive_deletes="all"
    )

    __table_args__ = (
        UniqueConstraint("event_id", "attempt_number", name="uq_runs_event_attempt"),
        CheckConstraint("attempt_number >= 1", name="ck_runs_attempt_positive"),
        CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at",
            name="ck_runs_finished_after_started",
        ),
        Index("ix_runs_status_started_at", "status", "started_at"),
    )

    @validates("run_type")
    def _validate_run_type(self, key: str, value: str) -> str:
        allowed_types = {"echo", "main_agent", "specialist", "dream", "maintenance"}
        if not isinstance(value, str) or value not in allowed_types:
            raise ValueError(
                f"Invalid run_type {value!r}. Expected one of: {sorted(allowed_types)}"
            )
        return value
