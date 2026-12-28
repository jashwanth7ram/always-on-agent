from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, func, text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from assistant.storage.base import Base
from assistant.storage.enums import SessionEndReason
from assistant.storage.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from assistant.storage.models.conversation import Conversation
    from assistant.storage.models.message import Message


class ChatSession(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One continuous stretch of a conversation."""

    __tablename__ = "sessions"

    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="RESTRICT"), index=True
    )
    # Each session gets a fresh LangGraph thread.
    thread_id: Mapped[UUID] = mapped_column(default=uuid4, unique=True)
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_reason: Mapped[SessionEndReason | None] = mapped_column(
        SAEnum(
            SessionEndReason,
            values_callable=lambda cls: [item.value for item in cls],
            native_enum=False,
            validate_strings=True,
            create_constraint=True,
            name="ck_sessions_end_reason",
        )
    )

    conversation: Mapped[Conversation] = relationship(back_populates="sessions", lazy="raise")
    messages: Mapped[list[Message]] = relationship(
        back_populates="session", lazy="raise", passive_deletes="all", order_by="Message.position"
    )

    __table_args__ = (
        CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="ck_sessions_end_pair"),
        Index(
            "uq_sessions_one_open",
            "conversation_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
            sqlite_where=text("ended_at IS NULL"),
        ),
    )
