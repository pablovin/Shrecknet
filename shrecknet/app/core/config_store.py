from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from shreckconfig import CORS_FIELDS, cors_file
from dotenv import dotenv_values
from shreckconfig.shreckworld import (
    DEFAULT_EMBEDDING_BACKEND, EmbeddingBackend, EmbeddingDevice, PdfParser,
    ShreckWorldRuntimeConfig, TableFormerMode, ParserDeviceSetting, publish_runtime_config,
)

from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.runtime_secrets import read_runtime_secret, validate_jwt_keypair

DEFAULT_DATABASE_FILENAME = "shrecknet.db"
DEFAULT_JOBS_DATABASE_FILENAME = "shrecknet_jobs.db"
CONFIG_DB_FILENAME = "shrecknet_config.db"
LEGACY_CONFIG_DB_FILENAME = "configs.db"
CONFIG_TABLE = "config_settings"
MIGRATION_COMPANION_TIMEOUTS_V1_KEY = "migration_companion_timeouts_v1_applied"
COMPANION_TIMEOUT_FIELDS = (
    'companion_tool_timeout_s', 'companion_web_timeout_s',
    'companion_routing_timeout_s', 'companion_evidence_timeout_s',
    'companion_retrieval_timeout_s', 'companion_turn_timeout_s',
)
COMPANION_TOOL_EVIDENCE_LIMIT = 5
COMPANION_WEB_QUERY_LIMIT = 2
DEFAULT_CONFIG_SEED_FILE = Path("/configs/shrecknet.initial.json")
SERVICE_CONNECTION_FIELDS = frozenset({
    'shreckllm_base_url', 'shreckworld_base_url', 'shreckrpg_base_url',
    'companion_web_search_url', 'companion_web_search_token',
})
RETIRED_COMPANION_FIELDS = frozenset({
    'companion_query_pipeline_version', 'companion_model_routing_enabled',
    'companion_web_backend', 'companion_web_enabled',
    'companion_shreckworld_url', 'companion_chronicles_url',
})
BOOTSTRAP_ENV_FIELDS = SERVICE_CONNECTION_FIELDS | frozenset(
    {
        "database_url",
        "jobs_database_url",
        "public_origin",
        "celery_broker_url",
        "celery_result_backend",
        "shreckllm_request_timeout_s",
        "shreckllm_max_retries",
        "jwt_private_key_pem",
        "jwt_public_key_pem",
        "neo4j_uri",
        "neo4j_user",
        "neo4j_password",
        "neo4j_database",
        "media_root",
        "backup_root",
        "backup_shreckworld_data_dir",
        "backup_shreckworld_media_dir",
        "backup_shreckrpg_data_dir",
        "backup_shreckllm_data_dir",
        "qdrant_url",
        # Lets a deployment choose CUDA without mutating persistent config.
        "embedding_device",
    }
)

_settings_cache: "Settings | None" = None
_settings_lock = threading.Lock()
_data_dir_cache: Path | None = None
logger = logging.getLogger(__name__)

CHARACTER_AGENT_MODEL_FIELDS = (
    "model_character_agent_character_incorporation",
    "model_character_agent_scene_interpretation",
    "model_character_agent_psychological_interpretation",
    "model_character_agent_decision_making",
)
COMPANION_MODEL_FIELDS = (
    "model_companion_routing", "model_companion_synthesis",
    "model_companion_interim", "model_companion_rapport_update",
    "model_companion_web_search", "model_companion_evidence",
)
LLM_TARGET_FIELDS = (
    *COMPANION_MODEL_FIELDS,
    "model_architect_scene_chunking",
    "model_architect_entity_proposal",
    "model_architect_milestone_proposal",
    "model_architect_entity_generation",
    "model_architect_ontology_discovery",
    "model_architect_ontology_schema",
    "model_architect_ontology_reconciliation",
    "model_agents_repair_json",
    "model_elder_planner",
    "model_elder_synthesis",
    "model_elder_character_incorporation",
    "model_novelist_analysis",
    "model_novelist_writer",
    "model_librarian_planner",
    "model_librarian_synthesis",
    "model_librarian_character_incorporation",
    *CHARACTER_AGENT_MODEL_FIELDS,
    "model_orchestrator_routing",
    "model_orchestrator_synthesis",
)
ALLOWED_OPENAI_MODELS = frozenset({"gpt-5", "gpt-5-nano", "gpt-4o-mini"})
LEGACY_EMBEDDING_MODEL_ID = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
ACTIVE_EMBEDDING_MODEL_ID = "intfloat/multilingual-e5-small"


ReasoningEffort = Literal["minimal", "low", "medium", "high", "xhigh", "max"]


class LLMModelTarget(BaseModel):
    provider: str = "openai"
    name: str = "gpt-5-nano"
    reasoning: bool = False
    web_search_enabled: bool = False
    reasoning_effort: ReasoningEffort | None = Field(default=None, repr=False)

    @classmethod
    def from_legacy(cls, model_name: str) -> "LLMModelTarget":
        normalized = str(model_name or "").strip() or "gpt-5-nano"
        return cls(provider="openai", name=normalized)


class UserCreationMode(str, Enum):
    STOPPED = "stopped"
    MODERATED = "moderated"
    ALLOWED = "allowed"


def _can_write_directory(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False

    probe = path / ".shrecknet-write-test"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _default_data_dir() -> Path:
    global _data_dir_cache
    if _data_dir_cache is not None:
        return _data_dir_cache

    repo_data_dir = Path(__file__).resolve().parents[2] / "databases"
    env_value = os.getenv("SHRECKNET_DATA_DIR")
    if env_value:
        data_dir = Path(env_value)
        if _can_write_directory(data_dir):
            _data_dir_cache = data_dir
            return _data_dir_cache
        logger.warning(
            "Configured SHRECKNET_DATA_DIR '%s' is not writable; falling back to '%s'.",
            data_dir,
            repo_data_dir,
        )

    docker_data_dir = Path("/data")
    if docker_data_dir.exists() and _can_write_directory(docker_data_dir):
        _data_dir_cache = docker_data_dir
        return _data_dir_cache

    _can_write_directory(repo_data_dir)
    _data_dir_cache = repo_data_dir
    return _data_dir_cache


def _sqlite_url(filename: str) -> str:
    data_dir = _default_data_dir()
    path = data_dir / filename
    if data_dir.is_absolute():
        return f"sqlite:///{path.as_posix()}"
    return f"sqlite:///./{path.as_posix()}"


LEGACY_VALIDATION_RETRIES = "character_agent_embodiment_semantic_correction_attempts"
VALIDATION_RETRIES = "character_agent_embodiment_validation_retries"
CHARACTER_AGENT_MODEL_SOURCES = {
    "model_character_agent_psychological_interpretation": "model_character_agent_scene_interpretation",
    "model_character_agent_decision_making": "model_character_agent_deliberation",
}
RETIRED_CHARACTER_AGENT_MODELS = (
    "model_character_agent_framing", "model_character_agent_deliberation",
)


def migrate_character_agent_model_values(values: dict[str, Any]) -> dict[str, Any]:
    """Upgrade stored/seed targets, preserving explicit canonical values and flags."""
    values = dict(values)
    for target, source in CHARACTER_AGENT_MODEL_SOURCES.items():
        if target not in values and source in values:
            values[target] = values[source]
    for key in RETIRED_CHARACTER_AGENT_MODELS:
        values.pop(key, None)
    return values


def normalize_validation_retry_settings(values: dict[str, Any]) -> dict[str, Any]:
    """Accept the deprecated input name, with the canonical name taking precedence."""
    values = dict(values)
    if LEGACY_VALIDATION_RETRIES in values:
        values.setdefault(VALIDATION_RETRIES, values.pop(LEGACY_VALIDATION_RETRIES))
    return values


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SHRECKNET_", extra="ignore", env_ignore_empty=True)
    shreckworld_embedding_backend: EmbeddingBackend = DEFAULT_EMBEDDING_BACKEND
    shreckworld_embedding_device: EmbeddingDevice = "cpu"
    shreckworld_pdf_parser: PdfParser = "docling"
    shreckworld_parser_device: ParserDeviceSetting = "auto"
    shreckworld_parser_table_structure_enabled: bool = True
    shreckworld_parser_table_former_mode: TableFormerMode = "fast"

    @model_validator(mode="before")
    @classmethod
    def legacy_validation_retries(cls, values):
        if not isinstance(values, dict):
            return values
        values = dict(values)
        legacy_env = os.getenv(f"SHRECKNET_{LEGACY_VALIDATION_RETRIES.upper()}")
        if legacy_env is not None and VALIDATION_RETRIES not in values and LEGACY_VALIDATION_RETRIES not in values:
            values[LEGACY_VALIDATION_RETRIES] = legacy_env
        return normalize_validation_retry_settings(values)

    @model_validator(mode="after")
    def validate_jwt_signing_keypair(self) -> "Settings":
        self.jwt_private_key_pem = self.jwt_private_key_pem.replace("\\n", "\n")
        self.jwt_public_key_pem = self.jwt_public_key_pem.replace("\\n", "\n")
        if bool(self.jwt_private_key_pem) != bool(self.jwt_public_key_pem):
            raise ValueError("Configure both SHRECKNET_JWT_PRIVATE_KEY_PEM and SHRECKNET_JWT_PUBLIC_KEY_PEM")
        if self.jwt_private_key_pem:
            validate_jwt_keypair(self.jwt_private_key_pem, self.jwt_public_key_pem)
        return self

    @model_validator(mode="after")
    def validate_shreckworld_embedding_device(self) -> "Settings":
        if self.shreckworld_embedding_backend != "torch" and self.shreckworld_embedding_device != "cpu":
            raise ValueError("ONNX and OpenVINO ShreckWorld embeddings require CPU")
        return self

    @property
    def character_agent_embodiment_semantic_correction_attempts(self) -> int:
        """Deprecated compatibility accessor; config serialization uses the new name."""
        return self.character_agent_embodiment_validation_retries

    app_name: str = "shrecknet"
    debug: bool = False
    public_origin: str = "http://localhost"
    database_url: str = _sqlite_url(DEFAULT_DATABASE_FILENAME)
    jobs_database_url: str = _sqlite_url(DEFAULT_JOBS_DATABASE_FILENAME)
    media_root: str = "./media"
    # Folder-based backup snapshots; empty means <media_root>/backups/snapshots.
    backup_root: str = ""
    # Newest snapshots to keep after each new one; 0 keeps everything.
    backup_retention_count: int = 0
    # Mount points of sibling apps' data, used only by the backup categories.
    backup_shreckworld_data_dir: str = ""
    backup_shreckworld_media_dir: str = ""
    backup_shreckrpg_data_dir: str = ""
    backup_shreckllm_data_dir: str = ""
    qdrant_url: str = "http://qdrant:6333"
    media_base_url: str = "/media"
    media_public_url: str | None = None
    max_image_upload_bytes: int = 5 * 1024 * 1024
    image_max_width: int = 640
    image_max_height: int = 480
    max_pdf_upload_bytes: int = 30 * 1024 * 1024
    library_max_pdf_bytes: int = 300 * 1024 * 1024
    old_database_url: str = ""

    neo4j_uri: str = "bolt://neo4j:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "VeryStrongPass123"
    neo4j_database: str = "neo4j"

    celery_broker_url: str = "redis://redis:6379/0"
    celery_result_backend: str = "redis://redis:6379/1"
    celery_task_always_eager: bool = False
    celery_expires_architect_seconds: int = 3600
    celery_expires_novelist_seconds: int = 3600
    celery_expires_reconciliation_seconds: int = 1800
    celery_stale_reaper_enabled: bool = True
    celery_stale_reaper_interval_seconds: int = 300
    celery_stale_reaper_max_task_age_seconds: int = 7200

    shreckllm_base_url: str = "http://localhost:8111"
    shreckworld_base_url: str = "http://localhost:8121"
    shreckrpg_base_url: str = "http://localhost:8200"
    shreckllm_request_timeout_s: float = 60.0
    # End-to-end client-side deadline for an asynchronously submitted shreckLLM
    # job.  This is intentionally separate from the HTTP request timeout.
    shreckllm_chat_job_timeout_s: float = Field(900.0, ge=30.0, le=7200.0)
    shreckllm_max_retries: int = 2
    llm_prewarm_on_startup: bool = True
    llm_prewarm_timeout_s: float = 300.0
    enable_ai_agents: bool = False
    user_creation_mode: UserCreationMode = UserCreationMode.MODERATED
    email_verification_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_tls_mode: str = "starttls"
    smtp_sender_email: str = ""
    smtp_sender_name: str = "Shrecknet"
    smtp_service_token: str = ""
    email_verification_frontend_url: str = ""
    email_verification_subject: str = "Confirm your Shrecknet account"
    email_verification_text_template: str = "Hello {{username}},\n\nConfirm your email address: {{verification_url}}"
    email_verification_html_template: str = "<p>Hello {{username}},</p><p><a href=\"{{verification_url}}\">Confirm your email address</a></p>"
    model_architect_scene_chunking: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_architect_entity_proposal: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_architect_milestone_proposal: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_architect_entity_generation: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_architect_ontology_discovery: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_architect_ontology_schema: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_architect_ontology_reconciliation: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_agents_repair_json: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_elder_planner: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_elder_synthesis: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_elder_character_incorporation: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    novelist_analysis_context_tokens: int = Field(64000, ge=24000)
    novelist_writer_context_tokens: int = Field(64000, ge=24000)
    model_novelist_analysis: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_novelist_writer: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_librarian_planner: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_librarian_synthesis: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_librarian_character_incorporation: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_character_agent_character_incorporation: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_character_agent_scene_interpretation: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_character_agent_psychological_interpretation: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_character_agent_decision_making: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    character_agent_embodiment_validation_retries: int = Field(
        1, ge=0, le=3
    )
    character_agent_embodiment_debug_artifacts_enabled: bool = True
    librarian_debug_artifacts_enabled: bool = True
    elder_debug_artifacts_enabled: bool = True
    model_orchestrator_routing: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    model_orchestrator_synthesis: LLMModelTarget = Field(
        default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash")
    )
    companion_web_images_enabled: bool = False
    companion_rich_response_enabled: bool = True
    companion_rich_response_timeout_s: float = Field(2, ge=0.1, le=10)
    companion_general_knowledge_policy: Literal["disabled", "labeled_opt_in"] = "disabled"
    companion_recovery_max_rounds: int = Field(1, ge=0, le=1)
    companion_recovery_max_calls: int = Field(2, ge=1, le=4)
    companion_routing_timeout_s: float = Field(600, ge=0.1, le=600)
    companion_evidence_timeout_s: float = Field(600, ge=0.1, le=600)
    companion_web_timeout_s: float = Field(600, ge=0.1, le=600)
    companion_interim_max_messages: int = Field(2, ge=0, le=3)
    companion_interim_min_interval_s: float = Field(8, ge=1, le=120)
    companion_interim_output_tokens: int = Field(100, ge=32, le=300)
    model_companion_web_search: LLMModelTarget = Field(default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash", web_search_enabled=True))
    model_companion_evidence: LLMModelTarget = Field(default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash"))
    companion_enabled: bool = False
    companion_interim_enabled: bool = False
    model_companion_routing: LLMModelTarget = Field(default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash"))
    model_companion_synthesis: LLMModelTarget = Field(default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash"))
    model_companion_interim: LLMModelTarget = Field(default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash"))
    model_companion_rapport_update: LLMModelTarget = Field(default_factory=lambda: LLMModelTarget(provider="openrouter", name="deepseek/deepseek-v4.1-flash"))
    companion_tool_timeout_s: float = Field(600, ge=0.1, le=600)
    companion_retrieval_timeout_s: float = Field(615, ge=0.1, le=660)
    companion_turn_timeout_s: int = Field(10200, ge=10, le=10800)
    # Days before a Knowledge Graph object that was sold or lost is deleted, if nothing links to it; 0 keeps them.
    knowledge_graph_let_go_days: int = Field(90, ge=0, le=3650)
    companion_event_retention_days: int = Field(7, ge=1, le=90)
    companion_rapport_max_attempts: int = Field(3, ge=1, le=10)
    companion_max_evidence_tokens: int = Field(10000, ge=100, le=32000)
    companion_output_tokens: int = Field(8000, ge=128, le=16000)
    companion_web_search_url: str = ""
    companion_web_search_token: str = ""
    companion_image_models: list[str] = Field(default_factory=lambda: ["openrouter/deepseek/deepseek-v4.1-flash"])
    companion_agent_trace_enabled: bool = False
    embedding_model_id: str = "intfloat/multilingual-e5-small"
    embedding_dimension: int = 384
    embedding_device: str = "cpu"
    # A value of 1 can introduce queueing under concurrent elder or embedding workloads.
    elder_embedding_inference_concurrency: int = 2
    elder_query_embedding_timeout_s: float = 10.0
    elder_embedding_warmup_on_worker_start: bool = True
    elder_embedding_manager_enabled: bool = True
    elder_embedding_queue_max_size: int = 500
    elder_embedding_batch_max_size: int = 32
    elder_embedding_batch_wait_ms: int = 15
    elder_embedding_cache_size: int = 10_000
    elder_embedding_request_timeout_s: float = 10.0
    embedding_runtime_enabled: bool = True
    embedding_runtime_queue_max_size: int = 500
    embedding_runtime_batch_max_size: int = 32
    embedding_runtime_batch_wait_ms: int = 15
    embedding_runtime_cache_size: int = 10_000
    embedding_runtime_request_timeout_s: float = 10.0
    embedding_runtime_startup_timeout_s: float = 20.0
    embedding_runtime_fail_open_health: bool = True
    semantic_embedding_strategy: str = "v2"
    semantic_embedding_version: str = "semantic-v2.0"
    semantic_embedding_long_text_threshold_tokens: int = 512
    semantic_embedding_chunk_target_tokens: int = 384
    semantic_embedding_chunk_overlap_tokens: int = 64
    embedding_chunk_size: int = 900
    embedding_chunk_overlap: int = 150
    event_publisher_mode: str = "logging"
    event_webhook_url: str | None = None

    jwt_issuer: str = "shrecknet"
    jwt_audience: str = "shreckrpg"
    jwt_kid: str = "shrecknet-dev-rsa-1"
    jwt_access_token_expiry_minutes: int = 60 * 24 * 365
    jwt_private_key_pem: str = Field(default_factory=lambda: read_runtime_secret("jwt_private_key.pem"))
    jwt_public_key_pem: str = Field(default_factory=lambda: read_runtime_secret("jwt_public_key.pem"))


    @property
    def companion_rich_response_active(self) -> bool:
        """Presentation is optional within the sole conversational query pipeline."""
        return self.companion_rich_response_enabled


def companion_required_turn_budget(settings: Settings) -> float:
    """Bound scope/routing, optional image interpretation and one synthesis retry.

    Tools execute concurrently in a single round. Initial/final identity, source
    validation and two synthesis calls each reserve a tool-timeout window.
    Saved outer deadlines are preserved; assessment/recovery settings are inactive.
    """
    return (3 * settings.companion_routing_timeout_s +
            settings.companion_evidence_timeout_s +
            5 * settings.companion_tool_timeout_s +
            settings.companion_retrieval_timeout_s +
            2 * settings.companion_rich_response_timeout_s + 60)


class AppConfig(BaseModel):
    app_name: str
    debug: bool


def _config_db_path() -> Path:
    return _default_data_dir() / CONFIG_DB_FILENAME


def _legacy_config_db_path() -> Path:
    return _default_data_dir() / LEGACY_CONFIG_DB_FILENAME


def _connect() -> sqlite3.Connection:
    db_path = _config_db_path()
    legacy_path = _legacy_config_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if not db_path.exists() and legacy_path.exists():
        legacy_path.replace(db_path)
    return sqlite3.connect(db_path.as_posix())


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {CONFIG_TABLE} (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.commit()


def _current_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True)


def _deserialize_value(raw: str) -> Any:
    return json.loads(raw)


def _repo_config_seed_file() -> Path:
    return Path(__file__).resolve().parents[3] / "configs" / "shrecknet.initial.json"


def _config_seed_file_candidates() -> list[Path]:
    configured = os.getenv("SHRECKNET_CONFIG_SEED_FILE")
    candidates: list[Path] = []
    if configured:
        candidates.append(Path(configured))
    candidates.extend([DEFAULT_CONFIG_SEED_FILE, _repo_config_seed_file()])
    return candidates


def _load_initial_settings_file() -> dict[str, Any]:
    for path in _config_seed_file_candidates():
        if not path.exists():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid Shrecknet config seed file '{path}': {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError(f"Invalid Shrecknet config seed file '{path}': expected JSON object")
        payload = migrate_character_agent_model_values(normalize_validation_retry_settings(payload))
        allowed = set(Settings.model_fields)
        payload = {key: value for key, value in payload.items() if key not in CORS_FIELDS and key not in RETIRED_COMPANION_FIELDS}
        unknown = sorted(set(payload) - allowed)
        if unknown:
            raise ValueError(
                f"Invalid Shrecknet config seed file '{path}': unknown keys {', '.join(unknown)}"
            )
        logger.info("Loaded Shrecknet config seed file: %s", path)
        return payload
    return {}


def _default_settings_dict() -> dict[str, Any]:
    defaults = Settings().model_dump()
    defaults.update(normalize_validation_retry_settings(_load_initial_settings_file()))
    return Settings(**defaults).model_dump()


def _explicit_env_overrides() -> dict[str, Any]:
    env_backed = Settings()
    overrides: dict[str, Any] = {}
    for field_name in BOOTSTRAP_ENV_FIELDS:
        env_key = f"SHRECKNET_{field_name.upper()}"
        if env_key in os.environ:
            overrides[field_name] = getattr(env_backed, field_name)
    # Service wiring has one source of truth: process env > deployment .env >
    # native localhost defaults. Compose supplies its internal DNS defaults.
    path = cors_file()
    deployment = dotenv_values(path, interpolate=False) if path.is_file() else {}
    for field_name in SERVICE_CONNECTION_FIELDS:
        key = f'SHRECKNET_{field_name.upper()}'
        value = os.environ.get(key, deployment.get(key))
        overrides[field_name] = value if value is not None else getattr(env_backed, field_name)
    return overrides


def _load_settings_from_db(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute(f"SELECT key, value FROM {CONFIG_TABLE}").fetchall()
    return {key: _deserialize_value(value) for key, value in rows}


def _migrate_companion_timeouts(conn: sqlite3.Connection, defaults: dict[str, Any]) -> None:
    """Raise saved call/round/turn limits once; later administrator edits win.

    Own the transaction and serialize the marker check with its writes so API
    and worker startup cannot apply this migration twice concurrently.
    """
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        current = _load_settings_from_db(conn)
        if current.get(MIGRATION_COMPANION_TIMEOUTS_V1_KEY):
            return
        saved = Settings(**{key: current.get(key, defaults[key]) for key in COMPANION_TIMEOUT_FIELDS})
        updates = {key: max(getattr(saved, key), Settings.model_fields[key].default)
                   for key in COMPANION_TIMEOUT_FIELDS}
        timestamp = _current_timestamp()
        conn.executemany(
            f'INSERT INTO {CONFIG_TABLE} (key, value, updated_at) VALUES (?, ?, ?) '
            'ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
            [(key, _serialize_value(value), timestamp) for key, value in updates.items()
             if key not in current or current[key] != value] +
            [(MIGRATION_COMPANION_TIMEOUTS_V1_KEY, _serialize_value(True), timestamp)],
        )


def _seed_defaults_if_needed(conn: sqlite3.Connection, *, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    defaults = _default_settings_dict() if defaults is None else defaults
    existing = {
        key: value
        for key, value in _load_settings_from_db(conn).items()
        if key not in BOOTSTRAP_ENV_FIELDS and key not in CORS_FIELDS
    }
    if LEGACY_VALIDATION_RETRIES in existing:
        normalized = normalize_validation_retry_settings(existing)
        # Validate before persisting and before seeding the canonical default.
        limit = Settings(**normalized).character_agent_embodiment_validation_retries
        conn.execute(
            f"INSERT INTO {CONFIG_TABLE} (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO NOTHING",
            (VALIDATION_RETRIES, _serialize_value(limit), _current_timestamp()),
        )
        conn.execute(f"DELETE FROM {CONFIG_TABLE} WHERE key = ?", (LEGACY_VALIDATION_RETRIES,))
        conn.commit()
        existing = normalized
    # Env-only bootstrap fields are sourced from environment and must not be seeded into DB.
    missing = {
        key: value
        for key, value in defaults.items()
        if key not in existing and key not in BOOTSTRAP_ENV_FIELDS
    }
    if missing:
        timestamp = _current_timestamp()
        conn.executemany(
            f"INSERT INTO {CONFIG_TABLE} (key, value, updated_at) VALUES (?, ?, ?)",
            [
                (key, _serialize_value(value), timestamp)
                for key, value in missing.items()
            ],
        )
        conn.commit()
    return {**defaults, **existing}


def _normalize_legacy_database_urls(conn: sqlite3.Connection) -> None:
    current_values = _load_settings_from_db(conn)
    updates: dict[str, str] = {}

    expected_database_url = _sqlite_url(DEFAULT_DATABASE_FILENAME)
    database_url = current_values.get("database_url")
    if isinstance(database_url, str):
        if "backend_2.db" in database_url:
            updates["database_url"] = expected_database_url
        elif (
            DEFAULT_DATABASE_FILENAME in database_url
            and database_url != expected_database_url
            and "SHRECKNET_DATABASE_URL" not in os.environ
        ):
            # Normalize stale absolute host paths (e.g. /home/.../shrecknet.db)
            # to the current runtime data directory (e.g. /data/shrecknet.db).
            updates["database_url"] = expected_database_url

    expected_jobs_database_url = _sqlite_url(DEFAULT_JOBS_DATABASE_FILENAME)
    jobs_database_url = current_values.get("jobs_database_url")
    if isinstance(jobs_database_url, str):
        if "backend_2_jobs.db" in jobs_database_url:
            updates["jobs_database_url"] = expected_jobs_database_url
        elif (
            DEFAULT_JOBS_DATABASE_FILENAME in jobs_database_url
            and jobs_database_url != expected_jobs_database_url
            and "SHRECKNET_JOBS_DATABASE_URL" not in os.environ
        ):
            # Normalize stale absolute host paths (e.g. /home/.../shrecknet_jobs.db)
            # to the current runtime data directory (e.g. /data/shrecknet_jobs.db).
            updates["jobs_database_url"] = expected_jobs_database_url

    if updates:
        timestamp = _current_timestamp()
        conn.executemany(
            f"""
            INSERT INTO {CONFIG_TABLE} (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value=excluded.value,
                updated_at=excluded.updated_at
            """,
            [
                (key, _serialize_value(value), timestamp)
                for key, value in updates.items()
            ],
        )
        conn.commit()


def _normalize_legacy_llm_targets(conn: sqlite3.Connection) -> None:
    current_values = _load_settings_from_db(conn)
    updates: dict[str, dict[str, Any]] = {}
    for field_name in LLM_TARGET_FIELDS:
        raw_value = current_values.get(field_name)
        if isinstance(raw_value, str):
            updates[field_name] = LLMModelTarget.from_legacy(raw_value).model_dump()
            continue
        if isinstance(raw_value, dict):
            provider = str(raw_value.get("provider") or "").strip()
            name = str(raw_value.get("name") or "").strip()
            reasoning = raw_value.get("reasoning", False)
            if not provider and not name:
                continue
            if provider and name and "reasoning" in raw_value:
                continue
            normalized = LLMModelTarget(
                provider=provider or "openai",
                name=name or "gpt-5-nano",
                reasoning=reasoning,
                reasoning_effort=raw_value.get("reasoning_effort"),
                web_search_enabled=raw_value.get("web_search_enabled", False),
            )
            updates[field_name] = normalized.model_dump()
    for field_name in LLM_TARGET_FIELDS:
        raw_value = current_values.get(field_name)
        if not isinstance(raw_value, dict):
            continue
        provider = str(raw_value.get("provider") or "").strip() or "openai"
        name = str(raw_value.get("name") or "").strip() or "gpt-5-nano"
        if not str(raw_value.get("provider") or "").strip() and not str(
            raw_value.get("name") or ""
        ).strip():
            continue
        normalized_name = name
        if provider == "openai" and name not in ALLOWED_OPENAI_MODELS:
            normalized_name = "gpt-5-nano"
        normalized = LLMModelTarget(
            provider=provider,
            name=normalized_name,
            reasoning=raw_value.get("reasoning", False),
            reasoning_effort=raw_value.get("reasoning_effort"),
            web_search_enabled=raw_value.get("web_search_enabled", False),
        ).model_dump()
        if raw_value != normalized:
            updates[field_name] = normalized

    if updates:
        timestamp = _current_timestamp()
        conn.executemany(
            f"""
            INSERT INTO {CONFIG_TABLE} (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value=excluded.value,
                updated_at=excluded.updated_at
            """,
            [
                (key, _serialize_value(value), timestamp)
                for key, value in updates.items()
            ],
        )
        conn.commit()


def _migrate_embedding_model(conn: sqlite3.Connection) -> None:
    """Move the former default to E5 while preserving an explicit custom model."""
    current_values = _load_settings_from_db(conn)
    if current_values.get("embedding_model_id") != LEGACY_EMBEDDING_MODEL_ID:
        return
    timestamp = _current_timestamp()
    conn.execute(
        f"""
        INSERT INTO {CONFIG_TABLE} (key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
        """,
        ("embedding_model_id", _serialize_value(ACTIVE_EMBEDDING_MODEL_ID), timestamp),
    )
    conn.commit()
    logger.info("Migrated embedding_model_id from %s to %s", LEGACY_EMBEDDING_MODEL_ID, ACTIVE_EMBEDDING_MODEL_ID)


def _migrate_novelist_v3_targets(conn: sqlite3.Connection) -> None:
    """Seed the two v3 roles and remove inactive V2 configuration keys."""
    current = _load_settings_from_db(conn)
    analysis = current.get("model_novelist_analysis") or current.get("model_novelist_planning") or current.get("model_novelist_critic")
    writer = current.get("model_novelist_writer") or current.get("model_novelist_chapter_writer") or current.get("model_novelist_prose")
    timestamp = _current_timestamp()
    for key, value in (("model_novelist_analysis", analysis), ("model_novelist_writer", writer)):
        if value is not None and key not in current:
            if isinstance(value, str):
                value = LLMModelTarget.from_legacy(value).model_dump()
            conn.execute(f"INSERT INTO {CONFIG_TABLE} (key, value, updated_at) VALUES (?, ?, ?)", (key, _serialize_value(value), timestamp))
    conn.executemany(f"DELETE FROM {CONFIG_TABLE} WHERE key = ?", [(key,) for key in ("model_novelist_planning", "model_novelist_prose", "model_novelist_critic", "model_novelist_chapter_writer")])
    conn.commit()


def _migrate_character_agent_targets(conn: sqlite3.Connection) -> None:
    """Atomically split model roles before normalization and default seeding.

    Insert only missing targets; never overwrite a user's new configuration.
    Validate all copied targets before any write or retired-key deletion.
    """
    current = _load_settings_from_db(conn)
    migrated = migrate_character_agent_model_values(current)
    additions = {}
    for key in CHARACTER_AGENT_MODEL_SOURCES:
        if key not in current and key in migrated:
            raw = migrated[key]
            target = LLMModelTarget.from_legacy(raw) if isinstance(raw, str) else LLMModelTarget.model_validate(raw)
            additions[key] = target.model_dump()
    timestamp = _current_timestamp()
    with conn:
        conn.executemany(
            f"INSERT INTO {CONFIG_TABLE} (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO NOTHING",
            [(key, _serialize_value(value), timestamp) for key, value in additions.items()],
        )
        conn.executemany(f"DELETE FROM {CONFIG_TABLE} WHERE key = ?",
                         [(key,) for key in RETIRED_CHARACTER_AGENT_MODELS])


def load_settings() -> Settings:
    conn = _connect()
    try:
        _ensure_schema(conn)
        with conn:
            conn.executemany(f"DELETE FROM {CONFIG_TABLE} WHERE key = ?", [(key,) for key in CORS_FIELDS | RETIRED_COMPANION_FIELDS | SERVICE_CONNECTION_FIELDS])
        _normalize_legacy_database_urls(conn)
        _migrate_character_agent_targets(conn)
        _normalize_legacy_llm_targets(conn)
        _migrate_novelist_v3_targets(conn)
        _migrate_embedding_model(conn)
        defaults = _default_settings_dict()
        conn.commit()
        _migrate_companion_timeouts(conn, defaults)
        merged = _seed_defaults_if_needed(conn, defaults=defaults)
    finally:
        conn.close()
    merged.update(_explicit_env_overrides())
    settings = Settings(**merged)
    _publish_shreckworld_config(settings)
    return settings


def _publish_shreckworld_config(settings: Settings) -> None:
    publish_runtime_config(
        _default_data_dir() / "service-config" / "shreckworld.json",
        ShreckWorldRuntimeConfig(
            embedding_backend=settings.shreckworld_embedding_backend,
            embedding_device=settings.shreckworld_embedding_device,
            pdf_parser=settings.shreckworld_pdf_parser,
            parser_device=settings.shreckworld_parser_device,
            parser_table_structure_enabled=settings.shreckworld_parser_table_structure_enabled,
            parser_table_former_mode=settings.shreckworld_parser_table_former_mode,
            model_architect_ontology_discovery=settings.model_architect_ontology_discovery.model_dump(),
            model_architect_ontology_schema=settings.model_architect_ontology_schema.model_dump(),
            model_architect_ontology_reconciliation=settings.model_architect_ontology_reconciliation.model_dump(),
        ),
    )


def get_settings() -> Settings:
    global _settings_cache
    with _settings_lock:
        if _settings_cache is None:
            _settings_cache = load_settings()
        return _settings_cache


def reload_settings() -> Settings:
    global _settings_cache
    with _settings_lock:
        _settings_cache = load_settings()
        return _settings_cache


def update_settings(updates: dict[str, Any]) -> Settings:
    global _settings_cache
    with _settings_lock:
        if set(updates) & CORS_FIELDS:
            raise ValueError("CORS is configured only in the shared .env file")
        retired = set(updates) & set(RETIRED_CHARACTER_AGENT_MODELS)
        if retired:
            raise ValueError(f"Retired CharacterAgent model settings: {', '.join(sorted(retired))}")
        current = _settings_cache or load_settings()
        settings_dict = current.model_dump()
        settings_dict.update(normalize_validation_retry_settings(updates))
        for field_name in LLM_TARGET_FIELDS:
            if field_name not in settings_dict:
                continue
            raw_value = settings_dict.get(field_name)
            if isinstance(raw_value, str):
                raise ValueError(
                    f"{field_name} must be an object with provider/name; legacy string values are not accepted"
                )
            elif isinstance(raw_value, dict):
                provider = str(raw_value.get("provider") or "").strip()
                name = str(raw_value.get("name") or "").strip()
                # A blank target is the intentional pre-provider startup state.
                # It is filled when Agents is enabled and shreckLLM has a usable model.
                if not provider and not name:
                    settings_dict[field_name] = LLMModelTarget(
                        provider="", name="", reasoning=raw_value.get("reasoning", False),
                        reasoning_effort=raw_value.get("reasoning_effort"),
                        web_search_enabled=raw_value.get("web_search_enabled", False),
                    ).model_dump()
                    continue
                if (provider or "openai") == "openai" and (name or "gpt-5-nano") not in ALLOWED_OPENAI_MODELS:
                    name = "gpt-5-nano"
                settings_dict[field_name] = LLMModelTarget(
                    provider=provider or "openai",
                    name=name or "gpt-5-nano",
                    reasoning=raw_value.get("reasoning", False),
                    reasoning_effort=raw_value.get("reasoning_effort"),
                    web_search_enabled=raw_value.get("web_search_enabled", False),
                ).model_dump()
        updated = Settings(**settings_dict).model_dump()
        # Env-only bootstrap fields must never be persisted in runtime DB settings.
        db_updated = {k: v for k, v in updated.items() if k not in BOOTSTRAP_ENV_FIELDS}
        conn = _connect()
        try:
            _ensure_schema(conn)
            timestamp = _current_timestamp()
            conn.executemany(
                f"""
                INSERT INTO {CONFIG_TABLE} (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                [
                    (key, _serialize_value(value), timestamp)
                    for key, value in db_updated.items()
                ],
            )
            conn.commit()
        finally:
            conn.close()
        effective = {**updated, **_explicit_env_overrides()}
        _settings_cache = Settings(**effective)
        _publish_shreckworld_config(_settings_cache)
        return _settings_cache


def get_app_config(current: Settings | None = None) -> AppConfig:
    s = current or get_settings()
    return AppConfig(app_name=s.app_name, debug=s.debug)


def is_shreckllm_configured(current: Settings | None = None) -> bool:
    s = current or get_settings()
    return bool(str(s.shreckllm_base_url or "").strip())
