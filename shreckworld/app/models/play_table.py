"""The Play Table: where the members of a ShreckTable play together.

Contract: Documentation/Architecture/PLAY_TABLE.md.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PlayTable(Base):
    """What is on the table. One for each ShreckTable, made when somebody first becomes its Game Master."""

    __tablename__ = "play_tables"

    table_id: Mapped[int] = mapped_column(ForeignKey("shrecktables.id", ondelete="CASCADE"), primary_key=True)
    # Who runs the game now. It changes from session to session and needs no role on the site.
    gm_user_id: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class PlayMessage(Base):
    """One line of the table's log: something said, a roll or a note of the table itself. Never changed or deleted."""

    __tablename__ = "play_messages"
    __table_args__ = (UniqueConstraint("table_id", "user_id", "idempotency_key", name="uq_play_message_idempotency"),
                      {"sqlite_autoincrement": True})

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    table_id: Mapped[int] = mapped_column(ForeignKey("shrecktables.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # chat, roll, gm
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # A roll: [{"sides", "sign", "rolls"}], a flat number with 0 sides, and what it adds up to.
    dice: Mapped[list | None] = mapped_column(JSON)
    total: Mapped[int | None] = mapped_column(Integer)
    # Only who wrote it and who was Game Master then see it: whoever runs the next session learns nothing from it.
    gm_only: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    gm_user_id: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
