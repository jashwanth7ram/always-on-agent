from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Text, UniqueConstraint, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from assistant.storage.base import Base
from assistant.storage.enums import MessageRole
from assistant.storage.mixins import UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from assistant.storage.models.event import Event
    from assistant.storage.models.session import ChatSession


class Message(UUIDPrimaryKeyMixin, Base):
    """One visible user or assistant message."""

    __tablename__ = "messages"

    session_id: Mapped[UUID] = mapped_column(ForeignKey("sessions.id", ondelete="RESTRICT"))
    event_id: Mapped[UUID] = mapped_column(ForeignKey("events.id", ondelete="RESTRICT"))
    role: Mapped[MessageRole] = mapped_column(
        SAEnum(
            MessageRole,
            values_callable=lambda cls: [item.value for item in cls],
            native_enum=False,
            validate_strings=True,
            create_constraint=True,
            name="ck_messages_role",
        )
    )
    content: Mapped[str] = mapped_column(Text)
    # Two messages saved together can have the same timestamp.
    position: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    session: Mapped[ChatSession] = relationship(back_populates="messages", lazy="raise")
    event: Mapped[Event] = relationship(back_populates="messages", lazy="raise")

    __table_args__ = (
        CheckConstraint("position > 0", name="ck_messages_positive_position"),
        UniqueConstraint("session_id", "position", name="uq_messages_session_position"),
        # A retry must not save the same question or reply twice.
        UniqueConstraint("event_id", "role", name="uq_messages_event_role"),
    )
