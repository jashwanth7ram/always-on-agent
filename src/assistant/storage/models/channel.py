from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import Boolean, ForeignKey, String, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from assistant.storage.base import Base
from assistant.storage.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from assistant.storage.models.event import Event
    from assistant.storage.models.outbox import Outbox
    from assistant.storage.models.owner import Owner


class Channel(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "channels"
    __table_args__ = (
        UniqueConstraint("channel_type", "external_id", name="uq_channels_type_external_id"),
    )

    owner_id: Mapped[UUID] = mapped_column(
        ForeignKey("owners.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    channel_type: Mapped[str] = mapped_column(String(30), nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true())

    owner: Mapped[Owner] = relationship(back_populates="channels", lazy="raise")
    events: Mapped[list[Event]] = relationship(
        back_populates="channel", lazy="raise", passive_deletes="all"
    )
    outbox_messages: Mapped[list[Outbox]] = relationship(
        back_populates="channel", lazy="raise", passive_deletes="all"
    )
