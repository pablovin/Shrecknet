from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def _id() -> str:
    return str(uuid4())


class GameRuleset(Base):
    __tablename__ = "game_engine_rulesets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    edition: Mapped[str] = mapped_column(String(100), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    definition_revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", nullable=False, index=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    approved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    definitions: Mapped[list[GameDefinition]] = relationship(back_populates="ruleset", cascade="all, delete-orphan")


class GameBinding(Base):
    __tablename__ = "game_engine_bindings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    ontology_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    ruleset_id: Mapped[str] = mapped_column(ForeignKey("game_engine_rulesets.id", ondelete="CASCADE"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(24), default="draft", nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint("ontology_id", "ruleset_id", name="uq_game_engine_binding_ontology_ruleset"),)


class GameDefinition(Base):
    __tablename__ = "game_engine_definitions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    ruleset_id: Mapped[str] = mapped_column(ForeignKey("game_engine_rulesets.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    provenance: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ruleset: Mapped[GameRuleset] = relationship(back_populates="definitions")


class GameRulesetVersion(Base):
    __tablename__ = "game_engine_versions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    ruleset_id: Mapped[str] = mapped_column(ForeignKey("game_engine_rulesets.id", ondelete="RESTRICT"), nullable=False, index=True)
    definition_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    definition_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    definitions_snapshot: Mapped[list] = mapped_column(JSON, nullable=False)
    dependency_pins: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="published", nullable=False, index=True)
    published_by: Mapped[str] = mapped_column(String(64), nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    supersedes_version_id: Mapped[str | None] = mapped_column(ForeignKey("game_engine_versions.id"), nullable=True)
    __table_args__ = (UniqueConstraint("ruleset_id", "definition_revision", name="uq_game_engine_version_revision"),)


class GameRulesetReview(Base):
    __tablename__ = "game_engine_reviews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    ruleset_id: Mapped[str] = mapped_column(ForeignKey("game_engine_rulesets.id", ondelete="CASCADE"), nullable=False, index=True)
    definition_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    reviewer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GameGenerationRun(Base):
    __tablename__ = "game_engine_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    ruleset_id: Mapped[str] = mapped_column(ForeignKey("game_engine_rulesets.id", ondelete="CASCADE"), nullable=False, index=True)
    binding_id: Mapped[str | None] = mapped_column(ForeignKey("game_engine_bindings.id", ondelete="SET NULL"), nullable=True)
    ontology_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    input_sources: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="queued", nullable=False, index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    retry_of_id: Mapped[str | None] = mapped_column(ForeignKey("game_engine_runs.id"), nullable=True)
    diagnostics: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (UniqueConstraint("owner_id", "idempotency_key", name="uq_game_engine_run_idempotency"),)


class ShreckTable(Base):
    __tablename__ = "shreck_tables"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    ontology_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("game_engine_versions.id", ondelete="RESTRICT"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    participants: Mapped[list[ShreckTableParticipant]] = relationship(back_populates="table", cascade="all, delete-orphan")


class ShreckTableParticipant(Base):
    __tablename__ = "shreck_table_participants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    table_id: Mapped[str] = mapped_column(ForeignKey("shreck_tables.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)
    character_agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    table: Mapped[ShreckTable] = relationship(back_populates="participants")
    __table_args__ = (UniqueConstraint("table_id", "user_id", name="uq_shreck_table_participant"),)


class WorldRuleset(Base):
    __tablename__ = "game_engine_world_rulesets"

    world_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version_id: Mapped[str | None] = mapped_column(
        ForeignKey("game_engine_versions.id", ondelete="RESTRICT")
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False)


class WorldCalendar(Base):
    """The period that a world's table is in, such as its campaign year (app/services/world_calendar.py)."""

    __tablename__ = "game_engine_world_calendars"

    world_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    period: Mapped[int] = mapped_column(Integer, nullable=False)
    # Whether the effects of a player's rolls that `ask` wait for a Game Master.
    approval: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False)


class DiceColour(Base):
    """The colour of a user's dice, `#rrggbb` (app/services/dice_colours.py)."""

    __tablename__ = "game_engine_dice_colours"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    colour: Mapped[str] = mapped_column(String(7), nullable=False)


class GameRule(Base):
    """An executable rule (`shreck-rule/1` JSON document), editable per world ontology.

    See Documentation/Architecture/GAME_ENGINE_RULES.md. Not a ruleset definition: rules are
    revisioned drafts here and enter ruleset versions only when publication is added.
    """

    __tablename__ = "game_engine_rules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    ontology_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    document: Mapped[dict] = mapped_column(JSON, nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    __table_args__ = (UniqueConstraint("ontology_id", "name", name="uq_game_engine_rule_name"),)


class GameExecution(Base):
    """Append-only execution log of rule runs (sandbox `test` and `live` play).

    `rule_id` is deliberately not a foreign key: a record outlives its rule and keeps the
    `rule_document` snapshot that ran.
    """

    __tablename__ = "game_engine_executions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    ontology_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    rule_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    rule_name: Mapped[str] = mapped_column(String(200), nullable=False)
    rule_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    rule_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    rule_document: Mapped[dict] = mapped_column(JSON, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    table_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    object_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    object_alias: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # Live play only (null for sandbox runs): the world whose active ruleset version supplied
    # the rule, that version, and the rule's `resolution` definition in it.
    world_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    definition_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    inputs: Mapped[dict] = mapped_column(JSON, nullable=False)
    values_read: Mapped[list] = mapped_column(JSON, nullable=False)
    dice: Mapped[list] = mapped_column(JSON, nullable=False)
    variables: Mapped[dict] = mapped_column(JSON, nullable=False)
    outcome: Mapped[dict] = mapped_column(JSON, nullable=False)
    trace: Mapped[list] = mapped_column(JSON, nullable=False)
    # Write-back (GAME_ENGINE_PLAY.md, decisions 7-12): the matched outcomes' effects and each
    # one's result. The only field updated after insert, once, when a live run's writes finish.
    effects: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    # True while one of them waits for a Game Master (GAME_ENGINE_PLAY.md, decision 13).
    waiting: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Live play: only Game Masters and who rolled see it (GAME_ENGINE_PLAY.md, decision 14).
    gm_only: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # A live run's client key: the same user repeating it gets this record back (decision 11).
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    __table_args__ = (UniqueConstraint("actor_id", "idempotency_key", name="uq_game_engine_execution_idempotency"),)


class GameCreation(Base):
    """A draft of a new Knowledge Graph object, made with its type's creation document.

    Drafts are never deleted, only `abandoned`: a Game Master can see every roll. Contract:
    Documentation/Architecture/CHARACTER_CREATION.md.
    """

    __tablename__ = "game_engine_creations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    world_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ontology_id: Mapped[int] = mapped_column(Integer, nullable=False)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False)
    entity_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # A copy: a later change to the blueprint's document doesn't reach drafts that have begun.
    document: Mapped[dict] = mapped_column(JSON, nullable=False)
    name: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    method: Mapped[str] = mapped_column(String(40), nullable=False)
    answers: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    # {step: [{"dice", "by", "at", "needed"}, ...]}: every roll, the last one counts.
    rolls: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    # One {"method", "rolls", "by", "at"} for every time the draft was started over.
    past: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    player_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)  # who will own the object
    # The batch sent to Shrecknet, kept while its answer is unknown so that the same one can be sent again.
    request: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    object_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class GameProcedure(Base):
    """One run of a stored object through a guided steps document, such as a character's year.

    An object has one open run at most (`open_key`). Runs are never deleted, only `abandoned`. Contract:
    Documentation/Architecture/PROCEDURES.md.
    """

    __tablename__ = "game_engine_procedures"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    world_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ontology_id: Mapped[int] = mapped_column(Integer, nullable=False)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False)
    object_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    object_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # Of a trial, which is never written: {"key", "title", "past": [{"period", "label", "lines", "created"}]}.
    trial: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # The object's id while the run is open or finishing, null afterwards. A trial has one for its user and object.
    open_key: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    # The Play Interface that it was started from; null for a document of the blueprint.
    interface_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # A copy: a later change to that document doesn't reach runs that have begun.
    document: Mapped[dict] = mapped_column(JSON, nullable=False)
    period: Mapped[int] = mapped_column(Integer, nullable=False)
    # The object and its linked objects as the run found them, with their revisions.
    start: Mapped[dict] = mapped_column(JSON, nullable=False)
    answers: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    # {step: {"dice", "by", "at"}}: the dice that count.
    rolls: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    # Dice that don't count any more: {"step", "dice", "by", "at", "why"}.
    past: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    closed: Mapped[list] = mapped_column(JSON, default=list, nullable=False)  # page keys
    # How often a Game Master opened a page again.
    reopened: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="open", nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    # The batch sent to Shrecknet, kept while its answer is unknown so that the same one can be sent again.
    request: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class GameContest(Base):
    """Bouts between objects of one entity type, such as a tournament.

    What a side suffers is kept here until its owner or a Game Master takes it onto the sheet. Contests are
    never deleted, only `abandoned`. Contract: Documentation/Architecture/CONTESTS.md.
    """

    __tablename__ = "game_engine_contests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    world_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ontology_id: Mapped[int] = mapped_column(Integer, nullable=False)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # A copy: a later change to the blueprint's document doesn't reach contests that have begun.
    document: Mapped[dict] = mapped_column(JSON, nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    settings: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    fighters: Mapped[list] = mapped_column(JSON, default=list, nullable=False)  # {"object_id", "name", "npc", "healed", "picture"}
    # `app.services.game_contests`: who meets whom, the round being played, the rounds before it, the losses.
    bouts: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    prize: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    # An uploaded picture behind the contest's page: its path on Shrecknet.
    background: Mapped[str | None] = mapped_column(String(500))
    # The Play Table that it belongs to: who leads that table is its Game Master, services/play_activities.py.
    table_id: Mapped[int | None] = mapped_column(Integer)
    # Worked out when the contest is finished: {"id", "fighter", "parts", "amount", "status", ...}.
    awards: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class GameHunt(Base):
    """A hunt of objects of one entity type after a quarry of its document, hour by hour.

    Never deleted, only `abandoned`. Contract: Documentation/Architecture/HUNTS.md.
    """

    __tablename__ = "game_engine_hunts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    world_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ontology_id: Mapped[int] = mapped_column(Integer, nullable=False)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # A copy, as a contest's.
    document: Mapped[dict] = mapped_column(JSON, nullable=False)
    settings: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    quarry: Mapped[str] = mapped_column(String(40), nullable=False)
    # `app.services.hunt_engine`: "phase", "hour", "hunters", "quarry", "log", "losses" and "awards".
    state: Mapped[dict] = mapped_column(JSON, nullable=False)
    # What the last actions changed: the state before each, with only the lengths of its log and losses.
    undo: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    background: Mapped[str | None] = mapped_column(String(500))
    # The Play Table that it belongs to: who leads that table is its Game Master, services/play_activities.py.
    table_id: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default="running", nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class GameTrade(Base):
    """One purchase or sale of a character (Documentation/Architecture/MARKET.md).

    `sending` while Shrecknet's answer is unknown, with the batch, so that the same one can be sent
    again; then `done`. A refused trade leaves no row.
    """

    __tablename__ = "game_engine_trades"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    world_id: Mapped[str] = mapped_column(String(64), nullable=False)
    ontology_id: Mapped[int] = mapped_column(Integer, nullable=False)
    object_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)  # who buys or sells
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)  # of what was asked for
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    counted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    thing_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="sending", nullable=False)
    request: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint("actor_id", "idempotency_key", name="uq_game_engine_trade_idempotency"),)
