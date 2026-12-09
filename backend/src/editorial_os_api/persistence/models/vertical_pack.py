from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from editorial_os_api.persistence.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class VerticalPackRecord(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Operator-created vertical pack version; immutable once ACTIVE or RETIRED."""

    __tablename__ = "vertical_packs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'RETIRED')",
            name="vertical_pack_status",
        ),
        UniqueConstraint("key", "version", name="vertical_pack_key_version"),
        Index(
            "uq_vertical_packs_active_key",
            "key",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
        ),
    )

    key: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="DRAFT", nullable=False)
    pack: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    pack_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    proposed_sources: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, default=list, nullable=False
    )
    channel_bindings: Mapped[dict[str, str]] = mapped_column(
        JSONB, default=dict, nullable=False
    )
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    activated_by: Mapped[str | None] = mapped_column(String(255))
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
