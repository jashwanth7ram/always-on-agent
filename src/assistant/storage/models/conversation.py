from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from assistant.storage.base import Base
from assistant.storage.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from assistant.storage.models.owner import Owner
    from assistant.storage.models.session import ChatSession


class Conversation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A chat that can continue across channels and sessions."""

    __tablename__ = "conversations"

    owner_id: Mapped[UUID] = mapped_column(ForeignKey("owners.id", ondelete="RESTRICT"), index=True)

    owner: Mapped[Owner] = relationship(back_populates="conversations", lazy="raise")
    sessions: Mapped[list[ChatSession]] = relationship(
        back_populates="conversation", lazy="raise", passive_deletes="all"
    )
