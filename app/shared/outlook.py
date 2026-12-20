"""Talks to Outlook through Microsoft Graph: log in, read emails and PDFs, save drafts.

It can never send an email: there is no send function in this file.
"""

from __future__ import annotations

import base64
import html
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.config import OutlookSettings
from app.shared.cleaners import clean_html
from app.shared.email import ConversationBundle, SourceDocument, SourceMessage

# Microsoft's web addresses for mail and for login.
GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
TOKEN_URL = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"

# httpx logs every request URL at INFO. Graph URLs carry the mailbox address,
# message and conversation IDs, and the token URL the tenant ID, so keep only
# its warnings and errors. Our own loggers are unaffected.
logging.getLogger("httpx").setLevel(logging.WARNING)


class OutlookError(RuntimeError):
    """Microsoft rejected a request."""


@dataclass
class FetchedDocument:
    """A downloaded attachment."""

    doc_id: str
    file_name: str
    mime_type: str
    data: bytes


@dataclass
class FetchedConversation:
    """One email thread with its downloaded files."""
    bundle: ConversationBundle
    documents: dict[str, FetchedDocument] = field(default_factory=dict)


@dataclass(frozen=True)
class MessageRef:
    """Only the ID and time of an email, used to spot new mail."""

    message_id: str
    internet_message_id: str | None
    conversation_id: str | None
    received_at: datetime


@dataclass(frozen=True)
class MessagePage:
    """One page of a long email list."""
    messages: list[MessageRef]
    has_more: bool  # Graph returned an @odata.nextLink


#: Fields read by discovery: no subject, sender or body.
_REF_FIELDS = "id,internetMessageId,conversationId,receivedDateTime"
_MESSAGE_FIELDS = "id,conversationId,subject,body,from,receivedDateTime,hasAttachments"


def _graph_time(when: datetime) -> str:
    """Write a time the way Microsoft expects it."""
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(raw: str) -> datetime:
    """Read a time sent by Microsoft."""
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


# Largest attachment downloaded. Keeps a huge scanned bundle out of memory.
MAX_ATTACHMENT_BYTES = 5_000_000


class OutlookClient:
    """The connection to one mailbox."""
    def __init__(
        self,
        settings: OutlookSettings,
        *,
        max_attachment_bytes: int = MAX_ATTACHMENT_BYTES,
        immutable_ids: bool = False,
    ) -> None:
        """Set up the connection."""
        self._s = settings
        self._max_bytes = max_attachment_bytes
        self._client = httpx.AsyncClient(base_url=GRAPH_BASE_URL, timeout=60.0)
        self._token: str | None = None
        self._headers = {"Prefer": 'IdType="ImmutableId"'} if immutable_ids else {}

    async def aclose(self) -> None:
        """Close the connection."""
        await self._client.aclose()

    async def __aenter__(self) -> OutlookClient:
        """Allow "async with OutlookClient(...)"."""
        return self

    async def __aexit__(self, *exc: object) -> None:
        """Close automatically at the end of "async with"."""
        await self.aclose()

    # -- auth ---------------------------------------------------------------

    async def access_token(self) -> str:
        """Log in to Microsoft and keep the token for later requests."""
        if self._token is not None:
            return self._token
        missing = self._s.missing()
        if missing:
            raise OutlookError(f"missing settings: {', '.join(missing)}")
        async with httpx.AsyncClient(timeout=30.0) as auth:
            resp = await auth.post(
                TOKEN_URL.format(tenant=self._s.azure_tenant_id),
                data={
                    "grant_type": "client_credentials",
                    "client_id": self._s.client_id,
                    "client_secret": self._s.client_secret,
                    "scope": "https://graph.microsoft.com/.default",
                },
            )
        if resp.status_code != 200:
            raise OutlookError(
                f"Azure AD refused the client-credentials grant ({resp.status_code}). "
                f"Check AZURE_TENANT_ID / AZURE_CLIENT_ID / AZURE_CLIENT_SECRET. {resp.text[:300]}"
            )
        self._token = str(resp.json()["access_token"])
        return self._token

    async def _get(self, url: str, **params: str) -> dict[str, Any]:
        """Make one read request, with clear error messages."""
        token = await self.access_token()
        resp = await self._client.get(
            url,
            headers={"Authorization": f"Bearer {token}", **self._headers},
            params=params or None,
        )
        if resp.status_code == 404:
            raise OutlookError(f"Graph returned 404 for {url} — is OUTLOOK_MAILBOX correct?")
        if resp.status_code == 403:
            raise OutlookError(
                f"Graph returned 403 for {url} — the app registration most likely lacks the "
                "Mail.Read *application* permission, or admin consent was never granted."
            )
        if resp.status_code != 200:
            raise OutlookError(f"Graph {resp.status_code} for {url}: {resp.text[:300]}")
        return dict(resp.json())

    # -- drafts --------------------------------------------------------------

    async def save_reply_draft(self, *, message_id: str, conversation_id: str, body: str) -> str:
        """Save a reply in the Drafts folder. It is NOT sent.

        If the thread already has a draft, nothing is written, so re-runs do not create copies.
        """
        quoted = conversation_id.replace("'", "''")
        # Look for an existing draft first.
        existing = await self._get(
            f"/users/{self._s.mailbox}/mailFolders/drafts/messages",
            **{"$filter": f"conversationId eq '{quoted}'", "$top": "1", "$select": "id"},
        )
        if existing.get("value"):
            return "exists"
        # Make the text safe to place inside an HTML email.
        content = html.escape(body).replace("\n", "<br>")
        resp = await self._client.post(
            f"/users/{self._s.mailbox}/messages/{message_id}/createReply",
            headers={"Authorization": f"Bearer {await self.access_token()}", **self._headers},
            json={"message": {"body": {"contentType": "HTML", "content": content}}},
        )
        if resp.status_code == 403:
            raise OutlookError("Graph returned 403: saving drafts needs Mail.ReadWrite")
        if resp.status_code != 201:
            raise OutlookError(f"Graph {resp.status_code} while creating a reply draft")
        return "saved"

    # -- reading ------------------------------------------------------------

    async def ping(self) -> dict[str, Any]:
        """Check the login and the mailbox without reading any email."""
        data = await self._get(
            f"/users/{self._s.mailbox}/mailFolders/{self._s.folder}",
            **{"$select": "displayName,totalItemCount,unreadItemCount"},
        )
        return {
            "mailbox": self._s.mailbox,
            "folder": data.get("displayName"),
            "total_items": data.get("totalItemCount"),
            "unread_items": data.get("unreadItemCount"),
        }

    async def fetch(self, *, limit: int, lookback_days: int) -> list[FetchedConversation]:
        """Get recent emails, grouped into threads."""
        since = datetime.now(UTC) - timedelta(days=lookback_days)
        payload = await self._get(
            f"/users/{self._s.mailbox}/mailFolders/{self._s.folder}/messages",
            **{
                "$filter": f"receivedDateTime ge {since.isoformat()}",
                "$orderby": "receivedDateTime desc",
                "$top": str(limit),
                "$select": _MESSAGE_FIELDS,
            },
        )

        by_conversation: dict[str, list[dict[str, Any]]] = {}
        for m in payload.get("value", []):
            by_conversation.setdefault(m["conversationId"], []).append(m)

        return [
            await self._build_conversation(conversation_id, raw)
            for conversation_id, raw in by_conversation.items()
        ]

    async def _build_conversation(
        self, conversation_id: str, raw: list[dict[str, Any]]
    ) -> FetchedConversation:
        """Turn Microsoft's raw data into our thread object and download the PDFs."""
        raw.sort(key=lambda m: m["receivedDateTime"])
        documents: dict[str, FetchedDocument] = {}
        messages: list[SourceMessage] = []
        for m in raw:
            docs = await self._attachments(m["id"]) if m.get("hasAttachments") else []
            for fetched in docs:
                documents[fetched.doc_id] = fetched
            messages.append(
                SourceMessage(
                    message_id=m["id"],
                    body=clean_html((m.get("body") or {}).get("content", "")),
                    sender=(m.get("from") or {}).get("emailAddress", {}).get("address", ""),
                    received_at=_parse_time(m["receivedDateTime"]),
                    documents=[
                        SourceDocument(
                            doc_id=d.doc_id, file_name=d.file_name, mime_type=d.mime_type
                        )
                        for d in docs
                    ],
                )
            )
        return FetchedConversation(
            bundle=ConversationBundle(
                conversation_id=conversation_id,
                subject=raw[0].get("subject"),
                messages=messages,
            ),
            documents=documents,
        )

    # -- the scheduled sync ---------------------------------------------------

    async def iter_message_pages(
        self, *, since: datetime, before: datetime | None, page_size: int
    ) -> AsyncIterator[MessagePage]:
        """List emails page by page, newest first (IDs and times only)."""
        flt = f"receivedDateTime ge {_graph_time(since)}"
        if before is not None:
            flt += f" and receivedDateTime lt {_graph_time(before)}"
        url: str | None = f"/users/{self._s.mailbox}/mailFolders/{self._s.folder}/messages"
        params: dict[str, str] = {
            "$filter": flt,
            "$orderby": "receivedDateTime desc",
            "$top": str(page_size),
            "$select": _REF_FIELDS,
        }
        while url:
            payload = await self._get(url, **params)
            url, params = payload.get("@odata.nextLink"), {}
            yield MessagePage(
                messages=[
                    MessageRef(
                        message_id=m["id"],
                        internet_message_id=m.get("internetMessageId"),
                        conversation_id=m.get("conversationId"),
                        received_at=_parse_time(m["receivedDateTime"]),
                    )
                    for m in payload.get("value", [])
                ],
                has_more=bool(url),
            )

    async def fetch_conversation(self, conversation_id: str) -> FetchedConversation | None:
        """Get every email of one thread."""
        quoted = conversation_id.replace("'", "''")
        url: str | None = f"/users/{self._s.mailbox}/mailFolders/{self._s.folder}/messages"
        params: dict[str, str] = {
            "$filter": f"conversationId eq '{quoted}'",
            "$top": "50",
            "$select": _MESSAGE_FIELDS,
        }
        raw: list[dict[str, Any]] = []
        while url:
            payload = await self._get(url, **params)
            raw.extend(payload.get("value", []))
            url, params = payload.get("@odata.nextLink"), {}
        if not raw:
            return None
        return await self._build_conversation(conversation_id, raw)

    async def _attachments(self, message_id: str) -> list[FetchedDocument]:
        """Download the PDF attachments of one email. Other files and very large files are skipped."""
        payload = await self._get(
            f"/users/{self._s.mailbox}/messages/{message_id}/attachments",
            **{"$select": "id,name,contentType,size,isInline"},
        )
        out: list[FetchedDocument] = []
        for a in payload.get("value", []):
            if a.get("isInline") or a.get("contentType") != "application/pdf":
                continue
            if a.get("size", 0) > self._max_bytes:
                continue
            full = await self._get(
                f"/users/{self._s.mailbox}/messages/{message_id}/attachments/{a['id']}"
            )
            raw = full.get("contentBytes")
            if not raw:
                continue
            out.append(
                FetchedDocument(
                    doc_id=f"{message_id}::{a['id']}",
                    file_name=a.get("name") or a["id"],
                    mime_type="application/pdf",
                    data=base64.b64decode(raw),
                )
            )
        return out
