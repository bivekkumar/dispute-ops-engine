"""Object storage (S3 API: MinIO locally, the organisation's S3 in production)
for result JSON and PDF attachments, and the ``dispute.stored_files`` rows that
record them.

Used by the scheduled sync only; the manual ``POST /run`` never stores
anything.

Object keys never contain personal data. They are built only from the tenant
slug, a date, our own UUIDs and the file's SHA-256, and every key is checked
against a strict pattern before use, so a file name, subject, UTR or account
number cannot end up in a key by accident. File names live inside the result
JSON object (which is private and encrypted at rest in production), never in
keys, object metadata or the database.

Layout (``<p>`` is the optional ``S3_PREFIX``)::

    <p><tenant>/results/YYYY/MM/DD/<result_id>.json
    <p><tenant>/attachments/YYYY/MM/DD/<email_id>/<sha256>.pdf   (date = email received)

Write order: the object first, then its ``stored_files`` row, in the caller's
transaction (the one that marks the email done). If that transaction rolls
back, the object stays as an orphan; an attachment's key is deterministic, so
the retry overwrites it with the same bytes, and orphaned result JSON is left
for a later cleanup sweep. A row therefore always points at an object that was
written.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from dispute.config import StorageSettings
from dispute.outlook import FetchedConversation
from dispute.tables import stored_files

#: Bumped when the result JSON layout changes, so old objects stay readable.
RESULT_SCHEMA_VERSION = 1

_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_PREFIX_RE = re.compile(r"(?:[a-z0-9][a-z0-9._-]*/)*")
#: Every key must match this: lowercase letters, digits and ``._-/`` only.
_KEY_RE = re.compile(r"[a-z0-9][a-z0-9._/-]{0,1023}")
_EXTENSIONS = {"application/pdf": "pdf", "application/json": "json"}


class StorageError(RuntimeError):
    """The object store refused or could not be reached. The message names the
    operation and key only, never file content. ``code`` is the S3 error code
    (``NoSuchKey``, ``AccessDenied``...) or the client exception name."""

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PutResult:
    key: str
    size_bytes: int
    sha256: str  # hex


class ObjectStore(Protocol):
    bucket: str

    async def put(self, key: str, data: bytes, content_type: str) -> PutResult: ...
    async def get(self, key: str) -> bytes: ...
    async def delete(self, key: str) -> None: ...


# --------------------------------------------------------------------------
# Keys
# --------------------------------------------------------------------------


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def check_key(key: str) -> str:
    """Raise unless ``key`` is a safe key (see ``_KEY_RE``, no ``..``)."""
    if not _KEY_RE.fullmatch(key) or ".." in key or "//" in key or key.endswith("/"):
        raise ValueError(f"unsafe object key {key!r}")
    return key


def normalize_prefix(prefix: str) -> str:
    prefix = prefix.strip()
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    if not _PREFIX_RE.fullmatch(prefix):
        raise ValueError(
            f"S3_PREFIX {prefix!r} may only contain lowercase letters, digits, '._-' and '/'"
        )
    return prefix


def _slug(tenant_slug: str) -> str:
    if not _SLUG_RE.fullmatch(tenant_slug):
        raise ValueError(f"tenant slug {tenant_slug!r} is not a safe key part")
    return tenant_slug


def _day(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y/%m/%d")


def result_key(prefix: str, tenant_slug: str, result_id: UUID, created_at: datetime) -> str:
    return check_key(
        f"{normalize_prefix(prefix)}{_slug(tenant_slug)}/results/{_day(created_at)}/{result_id}.json"
    )


def attachment_key(
    prefix: str,
    tenant_slug: str,
    owner_id: UUID,
    received_at: datetime,
    sha256: str,
    content_type: str,
) -> str:
    """``owner_id`` is the email's ``emails.id`` (or the result id when the
    message is not tracked). Deterministic, so a retry reuses the same key."""
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("sha256 must be 64 lowercase hex characters")
    ext = _EXTENSIONS.get(content_type, "bin")
    return check_key(
        f"{normalize_prefix(prefix)}{_slug(tenant_slug)}/attachments/"
        f"{_day(received_at)}/{owner_id}/{sha256}.{ext}"
    )


# --------------------------------------------------------------------------
# S3 client
# --------------------------------------------------------------------------


class S3ObjectStore:
    """boto3 behind ``asyncio.to_thread``: boto3 is synchronous, and a client
    is safe to share between threads once created."""

    def __init__(self, settings: StorageSettings, *, client: Any | None = None) -> None:
        if missing := settings.missing():
            raise StorageError(f"storage is not configured: missing {', '.join(missing)}")
        self.bucket = settings.bucket
        self.prefix = normalize_prefix(settings.prefix)
        self._sse = settings.sse
        self._kms_key_id = settings.kms_key_id
        self._client = client or self._make_client(settings)

    @staticmethod
    def _make_client(s: StorageSettings) -> Any:
        import boto3
        from botocore.config import Config

        kwargs: dict[str, Any] = {
            "config": Config(
                connect_timeout=5,
                read_timeout=60,
                retries={"max_attempts": 5, "mode": "standard"},
                s3={"addressing_style": s.addressing_style or "auto"},
            )
        }
        if s.endpoint_url:
            kwargs["endpoint_url"] = s.endpoint_url
        if s.region:
            kwargs["region_name"] = s.region
        if s.access_key_id:
            kwargs["aws_access_key_id"] = s.access_key_id
            kwargs["aws_secret_access_key"] = s.secret_access_key
        return boto3.client("s3", **kwargs)

    async def _call(self, operation: str, key: str | None, **params: Any) -> Any:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return await asyncio.to_thread(getattr(self._client, operation), **params)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", "?"))
            raise StorageError(f"{operation} {key or self.bucket} failed: {code}", code) from exc
        except BotoCoreError as exc:
            name = type(exc).__name__
            raise StorageError(f"{operation} {key or self.bucket} failed: {name}", name) from exc

    async def ensure_bucket(self, *, create: bool = False) -> bool:
        """True if the bucket exists. ``create=True`` is for local MinIO only;
        production buckets are provisioned (and their policy set) by the
        organisation, never by this app. Returns False only when the bucket is
        missing and ``create`` is False."""
        try:
            await self._call("head_bucket", None, Bucket=self.bucket)
            return True
        except StorageError as exc:
            # Only "not found" means missing; AccessDenied or a dead endpoint raises.
            if exc.code not in ("404", "NoSuchBucket", "NotFound"):
                raise
            if not create:
                return False
        await self._call("create_bucket", None, Bucket=self.bucket)
        return True

    async def put(self, key: str, data: bytes, content_type: str) -> PutResult:
        check_key(key)
        digest = hashlib.sha256(data).digest()
        params: dict[str, Any] = {
            "Bucket": self.bucket,
            "Key": key,
            "Body": data,
            "ContentType": content_type,
            # The server re-computes this and rejects the upload on mismatch.
            "ChecksumSHA256": base64.b64encode(digest).decode(),
        }
        if self._sse:
            params["ServerSideEncryption"] = self._sse
            if self._sse == "aws:kms":
                params["SSEKMSKeyId"] = self._kms_key_id
        await self._call("put_object", key, **params)
        return PutResult(key=key, size_bytes=len(data), sha256=digest.hex())

    async def get(self, key: str) -> bytes:
        check_key(key)
        response = await self._call("get_object", key, Bucket=self.bucket, Key=key)
        return await asyncio.to_thread(response["Body"].read)

    async def head(self, key: str) -> dict[str, Any]:
        check_key(key)
        return dict(await self._call("head_object", key, Bucket=self.bucket, Key=key))

    async def delete(self, key: str) -> None:
        check_key(key)
        await self._call("delete_object", key, Bucket=self.bucket, Key=key)


# --------------------------------------------------------------------------
# stored_files rows
# --------------------------------------------------------------------------


async def record_stored_file(
    conn: AsyncConnection,
    *,
    kind: str,
    bucket: str,
    put: PutResult,
    content_type: str,
    result_id: UUID | None = None,
    email_id: UUID | None = None,
) -> UUID:
    """Insert the row, or revive and refresh an existing one for the same
    object (a retry, or a key the retention sweep had marked deleted).
    Reviving restarts the retention clock (``created_at``), otherwise the next
    sweep would delete the object it just re-stored."""
    stmt = pg_insert(stored_files).values(
        kind=kind,
        result_id=result_id,
        email_id=email_id,
        bucket=bucket,
        object_key=put.key,
        content_type=content_type,
        size_bytes=put.size_bytes,
        sha256=put.sha256,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[stored_files.c.bucket, stored_files.c.object_key],
        set_={
            "size_bytes": stmt.excluded.size_bytes,
            "sha256": stmt.excluded.sha256,
            "content_type": stmt.excluded.content_type,
            "created_at": sa.func.now(),
            "deleted_at": None,
        },
    ).returning(stored_files.c.id)
    return (await conn.execute(stmt)).scalar_one()


async def _live_file_id(conn: AsyncConnection, bucket: str, key: str) -> UUID | None:
    return (
        await conn.execute(
            sa.select(stored_files.c.id).where(
                stored_files.c.bucket == bucket,
                stored_files.c.object_key == key,
                stored_files.c.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()


# --------------------------------------------------------------------------
# One conversation's files
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SavedFile:
    id: UUID
    kind: str  # result_json | attachment
    object_key: str
    sha256: str
    size_bytes: int
    uploaded: bool  # False: already stored by an earlier attempt, not re-sent


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def dump_json(document: Mapping[str, Any]) -> bytes:
    return json.dumps(
        document, ensure_ascii=False, sort_keys=True, indent=2, default=_json_default
    ).encode("utf-8")


async def save_conversation_files(
    store: ObjectStore,
    conn: AsyncConnection,
    *,
    tenant_slug: str,
    result_id: UUID,
    fetched: FetchedConversation,
    result: Mapping[str, Any],
    email_ids: Mapping[str, UUID],
    store_attachments: bool = True,
    now: datetime | None = None,
) -> list[SavedFile]:
    """Store a processed conversation's PDFs (optional) and its result JSON,
    and record each in ``stored_files`` using ``conn`` (the caller's
    transaction).

    ``result`` is the conversation's result as plain data (the ``/run``
    per-conversation shape: records, dropped, statuses). ``email_ids`` maps a
    Graph message id to its ``emails.id``.
    """
    prefix = getattr(store, "prefix", "")
    created_at = now or datetime.now(UTC)
    received = {m.message_id: m.received_at for m in fetched.bundle.messages}
    saved: list[SavedFile] = []
    manifest: list[dict[str, Any]] = []

    if store_attachments:
        for doc in fetched.documents.values():
            message_id = doc.doc_id.split("::", 1)[0]
            email_id = email_ids.get(message_id)
            sha = sha256_hex(doc.data)
            key = attachment_key(
                prefix,
                tenant_slug,
                email_id or result_id,
                received.get(message_id, created_at),
                sha,
                doc.mime_type,
            )
            existing = await _live_file_id(conn, store.bucket, key)
            if existing is not None:
                file_id, uploaded = existing, False
            else:
                put = await store.put(key, doc.data, doc.mime_type)
                file_id = await record_stored_file(
                    conn,
                    kind="attachment",
                    bucket=store.bucket,
                    put=put,
                    content_type=doc.mime_type,
                    result_id=result_id,
                    email_id=email_id,
                )
                uploaded = True
            saved.append(SavedFile(file_id, "attachment", key, sha, len(doc.data), uploaded))
            # File names are personal data: they go inside the private object only.
            manifest.append(
                {
                    "object_key": key,
                    "sha256": sha,
                    "size_bytes": len(doc.data),
                    "content_type": doc.mime_type,
                    "file_name": doc.file_name,
                    "message_id": message_id,
                }
            )

    document = {
        "schema_version": RESULT_SCHEMA_VERSION,
        "tenant": tenant_slug,
        "result_id": result_id,
        "conversation_id": fetched.bundle.conversation_id,
        "created_at": created_at,
        "attachments": manifest,
        "attachments_stored": store_attachments,
        "result": dict(result),
    }
    body = dump_json(document)
    key = result_key(prefix, tenant_slug, result_id, created_at)
    put = await store.put(key, body, "application/json")
    file_id = await record_stored_file(
        conn,
        kind="result_json",
        bucket=store.bucket,
        put=put,
        content_type="application/json",
        result_id=result_id,
    )
    saved.append(SavedFile(file_id, "result_json", key, put.sha256, put.size_bytes, True))
    return saved
