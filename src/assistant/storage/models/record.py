"""Owner-scoped records for timers, approvals, jobs, notes and site state."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from assistant.storage.base import Base
from assistant.storage.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class Record(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "records"
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("owners.id", ondelete="RESTRICT"))
    kind: Mapped[str] = mapped_column(String(32))
    key: Mapped[str] = mapped_column(String(180))
    state: Mapped[str] = mapped_column(String(24), server_default="active")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(server_default="1")
    due: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("owner_id", "kind", "key", name="uq_record_owner_kind_key"),
        Index("ix_record_due", "state", "due"),
    )
