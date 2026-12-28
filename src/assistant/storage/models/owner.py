from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, String, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from assistant.storage.base import Base
from assistant.storage.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from assistant.storage.models.channel import Channel
    from assistant.storage.models.conversation import Conversation
    from assistant.storage.models.event import Event


class Owner(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "owners"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, server_default="Asia/Kolkata")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true())

    channels: Mapped[list[Channel]] = relationship(
        back_populates="owner",
        lazy="raise",
        # Let PostgreSQL enforce RESTRICT even when the collection is loaded.
        passive_deletes="all",
    )
    events: Mapped[list[Event]] = relationship(
        back_populates="owner", lazy="raise", passive_deletes="all"
    )
    conversations: Mapped[list[Conversation]] = relationship(
        back_populates="owner", lazy="raise", passive_deletes="all"
    )
