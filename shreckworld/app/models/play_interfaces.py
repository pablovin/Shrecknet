"""Play Interfaces: what people open on a record, as drafts and published versions (app/services/play_interfaces.py)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.ontology_studio import uid


class PlayInterface(Base):
    __tablename__ = "play_interfaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    ontology_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # The whole `shreck-interface/1` document that is being worked on.
    draft: Mapped[dict] = mapped_column(JSON, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    published_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # `<entity id>:<blueprint column>` of a document that was moved here, so that it is moved once.
    origin: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint("ontology_id", "key", name="uq_play_interface_key"),
                      UniqueConstraint("ontology_id", "origin", name="uq_play_interface_origin"))


class PlayInterfaceVersion(Base):
    """What was published. A row never changes."""

    __tablename__ = "play_interface_versions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    interface_id: Mapped[str] = mapped_column(ForeignKey("play_interfaces.id", ondelete="CASCADE"), nullable=False, index=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    document: Mapped[dict] = mapped_column(JSON, nullable=False)
    # The entity types that it is for.
    entity_ids: Mapped[list] = mapped_column(JSON, nullable=False)
    # `{"refs": [{"kind", "name", "path", "is_key", "ids"}]}`: what the names in the body meant then.
    resolved_refs: Mapped[dict] = mapped_column(JSON, nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    published_by: Mapped[str] = mapped_column(String(64), nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint("interface_id", "number", name="uq_play_interface_version"),)


class PlayInterfaceSource(Base):
    """Where a world that was migrated takes its documents from. Without a row: published interfaces, else the blueprint."""

    __tablename__ = "play_interface_sources"

    ontology_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False)  # interfaces or blueprint
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False)


class PlayInterfaceInstance(Base):
    """A resumable run, with an immutable interface version and a fixed participant roster."""
    __tablename__ = "play_interface_instances"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    world_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    ontology_id: Mapped[int] = mapped_column(Integer, nullable=False)
    version_id: Mapped[str] = mapped_column(ForeignKey("play_interface_versions.id"), nullable=False)
    ruleset_version_id: Mapped[str | None] = mapped_column(String(36))
    actor_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    table_id: Mapped[int | None] = mapped_column(Integer)
    participants: Mapped[dict] = mapped_column(JSON, nullable=False)
    shared: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    page: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    finished: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
