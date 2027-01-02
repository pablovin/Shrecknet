"""The Play Table: where the members of a ShreckTable play together.

Contract: Documentation/Architecture/PLAY_TABLE.md.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PlayTable(Base):
    """What is on the table. One for each ShreckTable; initialized with the table creator."""

    __tablename__ = "play_tables"

    table_id: Mapped[int] = mapped_column(ForeignKey("shrecktables.id", ondelete="CASCADE"), primary_key=True)
    # Who runs the game now. It changes from session to session and needs no role on the site.
    gm_user_id: Mapped[str | None] = mapped_column(String(64))
    # The scene on the table. No foreign key, because scenes point at the table; deleting the scene that lies there is refused.
    scene_id: Mapped[int | None] = mapped_column(Integer)
    # The tournament or hunt that everybody plays now: {"kind", "id"}, services/play_activities.py.
    activity: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    ledger_sharing: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    # Goes up with every change of the stage, so that a page never puts an older state over a newer one.
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class PlayCharacter(Base):
    """Whom a member plays at this table: an object of the world's Knowledge Graph with a character sheet."""

    __tablename__ = "play_characters"

    table_id: Mapped[int] = mapped_column(ForeignKey("shrecktables.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    object_id: Mapped[str] = mapped_column(String(64), nullable=False)


class PlayMessage(Base):
    """One line of the table's log: something said, a roll or a note of the table itself. May be removed by its author or the active Game Master."""

    __tablename__ = "play_messages"
    __table_args__ = (UniqueConstraint("table_id", "user_id", "idempotency_key", name="uq_play_message_idempotency"),
                      {"sqlite_autoincrement": True})

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    table_id: Mapped[int] = mapped_column(ForeignKey("shrecktables.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # chat, roll, gm, activity
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # A roll: [{"sides", "sign", "rolls"}], a flat number with 0 sides, and what it adds up to.
    dice: Mapped[list | None] = mapped_column(JSON)
    total: Mapped[int | None] = mapped_column(Integer)
    # A roll from a character sheet: schemas/play_table.py, `SheetRun`.
    run: Mapped[dict | None] = mapped_column(JSON)
    # Only who wrote it and who was Game Master then see it: whoever runs the next session learns nothing from it.
    gm_only: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    gm_user_id: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class PlayPicture(Base):
    """A picture that was uploaded for a table. Its file is served only to those who may see it."""

    __tablename__ = "play_pictures"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    table_id: Mapped[int] = mapped_column(ForeignKey("shrecktables.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    # Whether the other Game Masters of the table see it too.
    shared: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    # When it was last shown to everybody, in milliseconds; null while only Game Masters know it.
    revealed: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class PlayScene(Base):
    """A place where the group is: a battle map with tokens, or a picture that only sets the mood."""

    __tablename__ = "play_scenes"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    table_id: Mapped[int] = mapped_column(ForeignKey("shrecktables.id", ondelete="CASCADE"), index=True)
    # Who made it; null for a scene from before this was kept.
    user_id: Mapped[str | None] = mapped_column(String(64))
    shared: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    is_map: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    folder: Mapped[list | None] = mapped_column(JSON)
    picture_id: Mapped[str | None] = mapped_column(ForeignKey("play_pictures.id", ondelete="SET NULL"))
    # Everything on the scene is measured in the pixels of its picture.
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    grid: Mapped[dict] = mapped_column(JSON, nullable=False)
    # Lengths of open and covered runs, see services/play_fog.py; null when nothing was ever covered.
    fog: Mapped[list | None] = mapped_column(JSON)
    # Whose turn it is, see services/play_turns.py; null while nobody takes turns.
    turns: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))


class PlayNpc(Base):
    """Somebody or something that a Game Master has prepared, to be put on a map once or many times."""

    __tablename__ = "play_npcs"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    table_id: Mapped[int] = mapped_column(ForeignKey("shrecktables.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    shared: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    name: Mapped[str] = mapped_column(String(70), nullable=False)
    picture_id: Mapped[str | None] = mapped_column(ForeignKey("play_pictures.id", ondelete="SET NULL"))
    colour: Mapped[str | None] = mapped_column(String(7))
    size: Mapped[float] = mapped_column(Float, default=1, nullable=False)
    # Values, rolls, notes and the character sheet: schemas/play_stage.py, `TokenCard`.
    card: Mapped[dict] = mapped_column(JSON, nullable=False)


class PlayToken(Base):
    """A piece on a battle map. One with a user belongs to that player, who may move it; the others are the Game Master's."""

    __tablename__ = "play_tokens"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scene_id: Mapped[int] = mapped_column(ForeignKey("play_scenes.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str | None] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    colour: Mapped[str | None] = mapped_column(String(7))
    size: Mapped[float] = mapped_column(Float, default=1, nullable=False)  # in squares
    x: Mapped[float] = mapped_column(Float, nullable=False)  # of its middle
    y: Mapped[float] = mapped_column(Float, nullable=False)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # No foreign key: an undo may bring back a token whose picture is gone.
    picture_id: Mapped[str | None] = mapped_column(String(36))
    # A copy of its NPC's, so that each one of many has its own values. Only the Game Master sees it.
    card: Mapped[dict | None] = mapped_column(JSON)
    # How it fares and what it suffers, by the names that everybody reads.
    state: Mapped[str | None] = mapped_column(String(40))
    statuses: Mapped[list | None] = mapped_column(JSON)
    # Where it stood before in this turn, oldest first; without a turn order only its last place. An enemy's is sent to the Game Master alone:
    # it could show what lies under the fog.
    path: Mapped[list] = mapped_column(JSON, default=list, nullable=False)


class PlayShape(Base):
    """Something drawn on a battle map, such as the area of a spell."""

    __tablename__ = "play_shapes"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scene_id: Mapped[int] = mapped_column(ForeignKey("play_scenes.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # circle, cone, line
    x: Mapped[float] = mapped_column(Float, nullable=False)
    y: Mapped[float] = mapped_column(Float, nullable=False)
    to_x: Mapped[float] = mapped_column(Float, nullable=False)
    to_y: Mapped[float] = mapped_column(Float, nullable=False)


class PlayUndo(Base):
    """One step that can be taken back: the rows as they were before it."""

    __tablename__ = "play_undos"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    table_id: Mapped[int] = mapped_column(ForeignKey("shrecktables.id", ondelete="CASCADE"), index=True)
    # The scene that was changed; null when another scene was laid on the table.
    scene_id: Mapped[int | None] = mapped_column(Integer)
    # [{"kind", "id", "before"}] in the order of the changes; before is null for a row that was new.
    changes: Mapped[list] = mapped_column(JSON, nullable=False)
