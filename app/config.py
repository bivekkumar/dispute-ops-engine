"""Settings that differ between installations, read from the environment or the .env file.

Only logins, addresses and on/off switches are here. Fixed values such as model
names and limits are constants next to the code that uses them.
Nothing secret is written in the code. See .env.example for every variable.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# Read .env once, at import, without overriding anything already exported in
# the real environment — so a container's env always wins over a stray file.
load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)


def _env(name: str, default: str = "") -> str:
    """Read one environment variable as text."""
    return os.environ.get(name, default).strip()


def _bool(name: str, default: bool) -> bool:
    """Read one environment variable as true or false."""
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
    """Where result files and PDFs are stored (AWS S3, or MinIO on your own computer)."""

    #: Empty for AWS S3; ``http://127.0.0.1:9000`` for local MinIO.
    endpoint_url: str = field(default_factory=lambda: _env("S3_ENDPOINT_URL"))
    region: str = field(default_factory=lambda: _env("S3_REGION"))
    bucket: str = field(default_factory=lambda: _env("S3_BUCKET"))
    access_key_id: str = field(default_factory=lambda: _env("S3_ACCESS_KEY_ID"), repr=False)
    secret_access_key: str = field(
        default_factory=lambda: _env("S3_SECRET_ACCESS_KEY"), repr=False
    )

    def missing(self) -> list[str]:
        """List the required storage settings that are not filled in."""
        out = [] if self.bucket else ["S3_BUCKET"]
        # One key without the other is a configuration mistake, not "use the role".
        if bool(self.access_key_id) != bool(self.secret_access_key):
            out.append("S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY (set both or neither)")
        return out


@dataclass(frozen=True)
class OutlookSettings:
    """Login details for Microsoft and the mailbox to read."""

    azure_tenant_id: str = field(default_factory=lambda: _env("AZURE_TENANT_ID"))
    client_id: str = field(default_factory=lambda: _env("AZURE_CLIENT_ID"))
    client_secret: str = field(default_factory=lambda: _env("AZURE_CLIENT_SECRET"), repr=False)
    mailbox: str = field(default_factory=lambda: _env("OUTLOOK_MAILBOX"))
    folder: str = field(default_factory=lambda: _env("OUTLOOK_FOLDER", "Inbox"))

    def missing(self) -> list[str]:
        """List the required Outlook settings that are not filled in."""
        names = {
            "AZURE_TENANT_ID": self.azure_tenant_id,
            "AZURE_CLIENT_ID": self.client_id,
            "AZURE_CLIENT_SECRET": self.client_secret,
            "OUTLOOK_MAILBOX": self.mailbox,
        }
        return [n for n, v in names.items() if not v]


@dataclass(frozen=True)
class DatabaseSettings:
    """How to connect to the PostgreSQL database."""

    url: str = field(default_factory=lambda: _env("DATABASE_URL"), repr=False)
    #: ``disable`` (local), ``require`` or ``verify-full`` (managed Postgres).
    ssl_mode: str = field(default_factory=lambda: _env("DB_SSL_MODE", "disable").lower())
    ssl_root_cert: str = field(default_factory=lambda: _env("DB_SSL_ROOT_CERT"))

    def missing(self) -> list[str]:
        """List database settings that are missing or wrong."""
        out = [] if self.url else ["DATABASE_URL"]
        if self.ssl_mode not in ("disable", "require", "verify-full"):
            out.append("DB_SSL_MODE (disable, require or verify-full)")
        return out


@dataclass(frozen=True)
class SchedulerSettings:
    """The scheduled sync: switched on from the environment, with fixed timings."""

    enabled: bool = field(default_factory=lambda: _bool("SCHEDULER_ENABLED", False))
    #: Minutes between run starts. Runs never overlap.
    interval_minutes: int = 15
    #: Emails claimed per run, as whole threads, newest first.
    email_limit: int = 25
    #: Waits before each retry; after the last, the email needs a person.
    retry_backoff_minutes: tuple[int, ...] = (15, 30, 60)
    #: How long a run's lock and claims last, renewed while it works.
    lock_lease_minutes: int = 30
    #: Each scan re-reads this far back, for mail that arrives late.
    scan_overlap_minutes: int = 60
    #: Messages per Microsoft Graph page, and pages per run.
    scan_page_size: int = 50
    scan_max_pages: int = 20
    #: Days to keep stored files. Database rows are kept.
    attachment_retention_days: int = 90
    result_retention_days: int = 180


@dataclass(frozen=True)
class Settings:
    """The main settings: the mailbox, the model endpoint and the draft switch."""

    outlook: OutlookSettings = field(default_factory=OutlookSettings)
    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", "https://api.openai.com/v1"))
    llm_api_key: str = field(default_factory=lambda: _env("LLM_API_KEY"), repr=False)
    #: Also save drafts to the mailbox's Drafts folder. Needs Mail.ReadWrite. Nothing is ever sent.
    save_drafts_to_outlook: bool = field(default_factory=lambda: _bool("SAVE_DRAFTS_TO_OUTLOOK", False))

    def missing(self) -> list[str]:
        """List the settings needed before any email can be processed."""
        return self.outlook.missing() + ([] if self.llm_api_key else ["LLM_API_KEY"])


def load_settings() -> Settings:
    """Read the main settings."""
    return Settings()


@dataclass(frozen=True)
class SyncSettings:
    """Everything the scheduled sync needs, grouped together."""

    app: Settings = field(default_factory=Settings)
    database: DatabaseSettings = field(default_factory=DatabaseSettings)
    storage: StorageSettings = field(default_factory=StorageSettings)
    scheduler: SchedulerSettings = field(default_factory=SchedulerSettings)

    def missing(self) -> list[str]:
        """List every missing setting across the groups."""
        return self.app.missing() + self.database.missing() + self.storage.missing()


def load_sync_settings() -> SyncSettings:
    """Read the settings for the scheduled sync."""
    return SyncSettings()


def scheduler_enabled() -> bool:
    """Is the scheduled sync switched on?"""
    return _bool("SCHEDULER_ENABLED", False)
