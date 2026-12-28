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
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from assistant.storage.base import Base
from assistant.storage.enums import EventStatus
from assistant.storage.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from assistant.storage.models.channel import Channel
    from assistant.storage.models.message import Message
    from assistant.storage.models.owner import Owner
    from assistant.storage.models.run import Run


class Event(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "events"

    owner_id: Mapped[UUID] = mapped_column(
        ForeignKey("owners.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    channel_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("channels.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )
    source: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
    )
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB(none_as_null=True),
        nullable=False,
    )
    status: Mapped[EventStatus] = mapped_column(
        SAEnum(
            EventStatus,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
            native_enum=False,
            validate_strings=True,
            create_constraint=True,
            name="ck_events_status",
            length=30,
        ),
        nullable=False,
        default=EventStatus.PENDING,
        server_default=EventStatus.PENDING.value,
    )
    deduplication_key: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        unique=True,
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    claimed_by: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    # Relationships
    owner: Mapped[Owner] = relationship(
        back_populates="events",
        lazy="raise",
    )
    channel: Mapped[Channel | None] = relationship(
        back_populates="events",
        lazy="raise",
    )
    runs: Mapped[list[Run]] = relationship(
        back_populates="event",
        lazy="raise",
        passive_deletes="all",
    )
    messages: Mapped[list[Message]] = relationship(
        back_populates="event", lazy="raise", passive_deletes="all"
    )

    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_events_attempts_non_negative"),
        # A second worker must not write to the same main chat.
        Index(
            "uq_events_active_chat",
            "event_type",
            unique=True,
            postgresql_where=text("event_type = 'chat_message' AND status = 'processing'"),
            sqlite_where=text("event_type = 'chat_message' AND status = 'processing'"),
        ),
        Index("ix_events_status_available_at", "status", "available_at"),
        Index("ix_events_status_lease_expires_at", "status", "lease_expires_at"),
    )
