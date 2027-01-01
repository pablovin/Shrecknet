"""Persistent, actor-scoped package job and cross-service commit checkpoint."""
from datetime import datetime
from sqlalchemy import DateTime, Integer, String, Text, JSON, func
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class ContentPackageJob(Base):
    __tablename__ = "content_package_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    ontology_id: Mapped[int] = mapped_column(Integer, index=True)
    actor_id: Mapped[str] = mapped_column(String(64), index=True)
    mode: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="queued")
    phase: Mapped[str] = mapped_column(String(32), default="pending")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    detail: Mapped[str] = mapped_column(String(255), default="Queued")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    selection: Mapped[dict] = mapped_column(JSON)
    confirmation: Mapped[str | None] = mapped_column(String(64), nullable=True)
    report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    graph_payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
