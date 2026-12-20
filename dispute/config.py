"""Settings, from the environment. No YAML, no config files.

Everything the engine needs to run is either an environment variable (set in
``.env``) or a constant in ``tenant.py``. Secrets — the Azure client secret,
the LLM API key — are read from the environment and never written to disk
by this code.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from dispute.llm import ModelSpec

# Read .env once, at import, without overriding anything already exported in
# the real environment — so a container's env always wins over a stray file.
load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int) -> int:
    raw = _env(name)
    return int(raw) if raw else default


def _bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be true or false, got {raw!r}")


@dataclass(frozen=True)
class StorageSettings:
    """S3-compatible object storage for result JSON and PDF attachments.

    MinIO locally, the organisation's S3 storage in production: the same code,
    switched by these variables only. Used by the scheduled sync; the manual
    ``POST /run`` never touches storage.

    Credentials are optional: when both are empty, boto3's default chain is
    used (an IAM role in AWS), so production needs no key in the environment.
    """

    #: Empty for AWS S3; ``http://127.0.0.1:9000`` for local MinIO.
    endpoint_url: str = field(default_factory=lambda: _env("S3_ENDPOINT_URL"))
    region: str = field(default_factory=lambda: _env("S3_REGION"))
    bucket: str = field(default_factory=lambda: _env("S3_BUCKET"))
    #: Optional key prefix inside the bucket (e.g. ``dispute/``), so one bucket
    #: can be shared. Lowercase letters, digits, ``._-/`` only.
    prefix: str = field(default_factory=lambda: _env("S3_PREFIX"))
    access_key_id: str = field(default_factory=lambda: _env("S3_ACCESS_KEY_ID"), repr=False)
    secret_access_key: str = field(
        default_factory=lambda: _env("S3_SECRET_ACCESS_KEY"), repr=False
    )
    #: ``path`` for MinIO; ``auto`` (virtual-hosted) for AWS.
    addressing_style: str = field(default_factory=lambda: _env("S3_ADDRESSING_STYLE", "auto"))
    #: Server-side encryption: empty (MinIO without KMS), ``AES256`` or ``aws:kms``.
    sse: str = field(default_factory=lambda: _env("S3_SSE"))
    kms_key_id: str = field(default_factory=lambda: _env("S3_KMS_KEY_ID"), repr=False)
    #: Store PDF attachments as well as the result JSON.
    store_attachments: bool = field(default_factory=lambda: _bool("STORE_ATTACHMENTS", True))

    def missing(self) -> list[str]:
        out = [] if self.bucket else ["S3_BUCKET"]
        # One key without the other is a configuration mistake, not "use the role".
        if bool(self.access_key_id) != bool(self.secret_access_key):
            out.append("S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY (set both or neither)")
        if self.sse == "aws:kms" and not self.kms_key_id:
            out.append("S3_KMS_KEY_ID (required when S3_SSE=aws:kms)")
        return out


@dataclass(frozen=True)
class OutlookSettings:
    """Azure AD app registration + which mailbox to read.

    The app needs the ``Mail.Read`` *application* permission (not delegated),
    granted admin consent on the tenant.
    """

    azure_tenant_id: str = field(default_factory=lambda: _env("AZURE_TENANT_ID"))
    client_id: str = field(default_factory=lambda: _env("AZURE_CLIENT_ID"))
    client_secret: str = field(default_factory=lambda: _env("AZURE_CLIENT_SECRET"), repr=False)
    mailbox: str = field(default_factory=lambda: _env("OUTLOOK_MAILBOX"))
    folder: str = field(default_factory=lambda: _env("OUTLOOK_FOLDER", "Inbox"))

    def missing(self) -> list[str]:
        names = {
            "AZURE_TENANT_ID": self.azure_tenant_id,
            "AZURE_CLIENT_ID": self.client_id,
            "AZURE_CLIENT_SECRET": self.client_secret,
            "OUTLOOK_MAILBOX": self.mailbox,
        }
        return [n for n, v in names.items() if not v]


def _minutes_list(name: str, default: str) -> tuple[int, ...]:
    raw = _env(name, default)
    try:
        values = tuple(int(part) for part in raw.split(",") if part.strip())
    except ValueError:
        raise ValueError(f"{name} must be comma-separated whole minutes, got {raw!r}") from None
    if any(v < 1 for v in values):
        raise ValueError(f"{name}: every delay must be at least 1 minute, got {raw!r}")
    return values


def _at_least(name: str, default: int, minimum: int) -> int:
    value = _int(name, default)
    if value < minimum:
        raise ValueError(f"{name} must be a whole number >= {minimum}, got {value}")
    return value


@dataclass(frozen=True)
class DatabaseSettings:
    """PostgreSQL for the scheduled sync (schema ``dispute``). Same variables
    as ``migrations/env.py``."""

    url: str = field(default_factory=lambda: _env("DATABASE_URL"), repr=False)
    #: ``disable`` (local), ``require`` or ``verify-full`` (managed Postgres).
    ssl_mode: str = field(default_factory=lambda: _env("DB_SSL_MODE", "disable").lower())
    ssl_root_cert: str = field(default_factory=lambda: _env("DB_SSL_ROOT_CERT"))

    def missing(self) -> list[str]:
        out = [] if self.url else ["DATABASE_URL"]
        if self.ssl_mode not in ("disable", "require", "verify-full"):
            out.append("DB_SSL_MODE (disable, require or verify-full)")
        return out


@dataclass(frozen=True)
class SchedulerSettings:
    """The scheduled sync. Off unless ``SCHEDULER_ENABLED=true``; values are
    validated when settings load, so a bad one stops startup instead of
    misbehaving later."""

    enabled: bool = field(default_factory=lambda: _bool("SCHEDULER_ENABLED", False))
    #: Minutes between run starts. A run longer than this delays the next one;
    #: runs never overlap.
    interval_minutes: int = field(
        default_factory=lambda: _at_least("SCHEDULE_INTERVAL_MINUTES", 15, 1)
    )
    #: Emails claimed per run, whole threads newest first. Due retries count
    #: toward it. A single thread over the limit is still taken whole.
    email_limit: int = field(default_factory=lambda: _at_least("SCHEDULE_EMAIL_LIMIT", 25, 1))
    #: Wait before each retry; when all are used up the email is needs_review.
    #: "15,30,60" = first try + 3 retries.
    retry_backoff_minutes: tuple[int, ...] = field(
        default_factory=lambda: _minutes_list("SCHEDULE_RETRY_BACKOFF_MINUTES", "15,30,60")
    )
    lock_lease_minutes: int = field(
        default_factory=lambda: _at_least("SCHEDULE_LOCK_LEASE_MINUTES", 30, 1)
    )
    scan_overlap_minutes: int = field(
        default_factory=lambda: _at_least("SCHEDULE_SCAN_OVERLAP_MINUTES", 60, 0)
    )
    scan_page_size: int = field(default_factory=lambda: _at_least("SCHEDULE_SCAN_PAGE_SIZE", 50, 1))
    scan_max_pages: int = field(default_factory=lambda: _at_least("SCHEDULE_SCAN_MAX_PAGES", 20, 1))
    #: ``now`` (no backfill) or an ISO date-time; parsed by ``first_run_floor``.
    first_run_from: str = field(default_factory=lambda: _env("SCHEDULE_FIRST_RUN_FROM", "now"))
    #: Days to keep stored objects; 0 keeps them forever. Rows are never deleted.
    attachment_retention_days: int = field(
        default_factory=lambda: _at_least("RETENTION_ATTACHMENT_DAYS", 90, 0)
    )
    result_retention_days: int = field(
        default_factory=lambda: _at_least("RETENTION_RESULT_DAYS", 180, 0)
    )

    def __post_init__(self) -> None:
        if self.first_run_from.lower() != "now":
            self.first_run_floor(None)  # raises on a bad value

    def first_run_floor(self, source_created_at: datetime | None) -> datetime | None:
        """The oldest receive time the sync will ever look at. ``now`` means
        the moment the mail source was first registered (its ``created_at``)."""
        if self.first_run_from.lower() == "now":
            return source_created_at
        try:
            value = datetime.fromisoformat(self.first_run_from)
        except ValueError:
            raise ValueError(
                f"SCHEDULE_FIRST_RUN_FROM must be 'now' or an ISO date-time, "
                f"got {self.first_run_from!r}"
            ) from None
        if value.tzinfo is None:
            raise ValueError("SCHEDULE_FIRST_RUN_FROM needs a time zone, e.g. +05:30 or Z")
        return value


@dataclass(frozen=True)
class Settings:
    outlook: OutlookSettings = field(default_factory=OutlookSettings)

    llm_base_url: str = field(
        default_factory=lambda: _env("LLM_BASE_URL", "https://api.openai.com/v1")
    )
    llm_api_key: str = field(default_factory=lambda: _env("LLM_API_KEY"), repr=False)

    extract_model: str = field(default_factory=lambda: _env("EXTRACT_MODEL", "gpt-4o"))
    vision_model: str = field(default_factory=lambda: _env("VISION_MODEL", "gpt-4o"))
    repair_model: str = field(default_factory=lambda: _env("REPAIR_MODEL", "gpt-4o-mini"))
    orchestrator_model: str = field(
        default_factory=lambda: _env("ORCHESTRATOR_MODEL", "gpt-4o-mini")
    )

    supervisor_model: str = field(
        default_factory=lambda: _env("SUPERVISOR_MODEL", "gpt-4o-mini")
    )
    reply_model: str = field(default_factory=lambda: _env("REPLY_MODEL", "gpt-4o"))
    #: Also save drafts to the mailbox's Drafts folder. Needs Mail.ReadWrite.
    #: Nothing is ever sent.
    save_drafts_to_outlook: bool = field(
        default_factory=lambda: _bool("SAVE_DRAFTS_TO_OUTLOOK", False)
    )

    #: Which OCR strategies to try, in order. Drop "vision_llm" to guarantee
    #: no document is ever sent to a vision model.
    ocr_chain: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            s.strip() for s in _env("OCR_CHAIN", "native_pdf,vision_llm").split(",") if s.strip()
        )
    )
    #: Pages rendered as images per read (tesseract, vision_llm: slow, or paid
    #: per page). 0 = no cap. Native PDF text is never capped.
    ocr_max_pages: int = field(default_factory=lambda: _at_least("OCR_MAX_PAGES", 40, 0))

    #: Extraction in parts. A conversation estimated over
    #: ``EXTRACT_MAX_INPUT_TOKENS``, or one whose single request comes back too
    #: large, is split into parts of about ``EXTRACT_CHUNK_TOKENS``, sent
    #: ``EXTRACT_CONCURRENCY`` at a time, and their records merged.
    extract_max_input_tokens: int = field(
        default_factory=lambda: _at_least("EXTRACT_MAX_INPUT_TOKENS", 100_000, 1_000)
    )
    extract_chunk_tokens: int = field(
        default_factory=lambda: _at_least("EXTRACT_CHUNK_TOKENS", 8_000, 1_000)
    )
    extract_concurrency: int = field(
        default_factory=lambda: _at_least("EXTRACT_CONCURRENCY", 3, 1)
    )

    #: How many messages one fetch pulls, and how far back the first one looks.
    page_limit: int = field(default_factory=lambda: _int("PAGE_LIMIT", 25))
    lookback_days: int = field(default_factory=lambda: _int("LOOKBACK_DAYS", 7))

    #: Largest attachment to download, in bytes. Keeps a 40MB scanned bundle
    #: from being pulled into memory.
    max_attachment_bytes: int = field(
        default_factory=lambda: _int("MAX_ATTACHMENT_BYTES", 5_000_000)
    )

    def model(self, name: str) -> ModelSpec:
        return ModelSpec(id=getattr(self, f"{name}_model"))

    def missing(self) -> list[str]:
        return self.outlook.missing() + ([] if self.llm_api_key else ["LLM_API_KEY"])


def load_settings() -> Settings:
    return Settings()


@dataclass(frozen=True)
class SyncSettings:
    """Everything the scheduled sync needs. Kept apart from ``Settings`` so the
    manual ``POST /run`` never parses (or fails on) a scheduler variable."""

    app: Settings = field(default_factory=Settings)
    database: DatabaseSettings = field(default_factory=DatabaseSettings)
    storage: StorageSettings = field(default_factory=StorageSettings)
    scheduler: SchedulerSettings = field(default_factory=SchedulerSettings)

    def missing(self) -> list[str]:
        return self.app.missing() + self.database.missing() + self.storage.missing()


def load_sync_settings() -> SyncSettings:
    return SyncSettings()


def scheduler_enabled() -> bool:
    """Read only ``SCHEDULER_ENABLED``, so the API's startup never parses the
    other scheduler variables while the scheduler is off."""
    return _bool("SCHEDULER_ENABLED", False)
