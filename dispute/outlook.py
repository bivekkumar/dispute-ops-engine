"""Read a mailbox over Microsoft Graph.

OAuth2 client-credentials against Azure AD, then
``GET /users/{mailbox}/mailFolders/{folder}/messages``. The app registration
needs the **application** permission ``Mail.Read`` (not delegated), with admin
consent granted on the tenant.

The client itself keeps no state. ``fetch`` (manual ``/run``) asks for
messages newer than ``lookback_days`` and returns them with every PDF
attachment's bytes already downloaded. The scheduled sync (``dispute.sync``)
keeps its cursor in Postgres and uses ``iter_message_pages`` (discovery, IDs
only) and ``fetch_conversation`` (one thread, with PDFs).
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

from dispute.config import OutlookSettings
from dispute.models import ConversationBundle, SourceDocument, SourceMessage
from dispute.toolkit import clean_html

GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
TOKEN_URL = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"

# httpx logs every request URL at INFO. Graph URLs carry the mailbox address,
# message and conversation IDs, and the token URL the tenant ID, so keep only
# its warnings and errors. Our own loggers are unaffected.
logging.getLogger("httpx").setLevel(logging.WARNING)


class OutlookError(RuntimeError):
    """Graph said no. Carries enough to tell a bad secret from a bad mailbox."""


@dataclass
class FetchedDocument:
    """One attachment, already downloaded."""

    doc_id: str
    file_name: str
    mime_type: str
    data: bytes


@dataclass
class FetchedConversation:
    bundle: ConversationBundle
    documents: dict[str, FetchedDocument] = field(default_factory=dict)


@dataclass(frozen=True)
class MessageRef:
    """One message as the scheduled sync's discovery sees it: IDs and time only."""

    message_id: str
    internet_message_id: str | None
    conversation_id: str | None
    received_at: datetime


@dataclass(frozen=True)
class MessagePage:
    messages: list[MessageRef]
    has_more: bool  # Graph returned an @odata.nextLink


#: Fields read by discovery: no subject, sender or body.
_REF_FIELDS = "id,internetMessageId,conversationId,receivedDateTime"
_MESSAGE_FIELDS = "id,conversationId,subject,body,from,receivedDateTime,hasAttachments"


def _graph_time(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


class OutlookClient:
    def __init__(
        self,
        settings: OutlookSettings,
        *,
        max_attachment_bytes: int,
        immutable_ids: bool = False,
    ) -> None:
        """``immutable_ids=True`` (the scheduled sync) asks Graph for IDs that
        survive a message being moved between folders, so a tracked message
        keeps its ID. The manual ``/run`` leaves it off, as before."""
        self._s = settings
        self._max_bytes = max_attachment_bytes
        self._client = httpx.AsyncClient(base_url=GRAPH_BASE_URL, timeout=60.0)
        self._token: str | None = None
        self._headers = {"Prefer": 'IdType="ImmutableId"'} if immutable_ids else {}

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> OutlookClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # -- auth ---------------------------------------------------------------

    async def access_token(self) -> str:
        """Cached for the life of this client. A run is short enough that a
        token minted at the start is still valid at the end."""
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
        """``url`` is a Graph path, or an absolute ``@odata.nextLink`` (which
        already carries its query, so no ``params``)."""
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
        """Save ``body`` as a reply draft to ``message_id``. Never sends.

        Returns ``exists`` without writing when the conversation already has a
        draft, so a re-run or a retry doesn't pile up copies."""
        quoted = conversation_id.replace("'", "''")
        existing = await self._get(
            f"/users/{self._s.mailbox}/mailFolders/drafts/messages",
            **{"$filter": f"conversationId eq '{quoted}'", "$top": "1", "$select": "id"},
        )
        if existing.get("value"):
            return "exists"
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
        """Prove the credentials, the mailbox and the folder work, without
        reading mail. Reads folder metadata rather than ``/users/{mailbox}``,
        which would need ``User.Read.All`` on top of ``Mail.Read``."""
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
        """Messages newer than ``lookback_days``, grouped into conversations,
        with every eligible PDF attachment downloaded."""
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
        """Raw Graph messages of one conversation → bundle + downloaded PDFs."""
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
                channel="email",
                subject=raw[0].get("subject"),
                messages=messages,
            ),
            documents=documents,
        )

    # -- the scheduled sync ---------------------------------------------------

    async def iter_message_pages(
        self, *, since: datetime, before: datetime | None, page_size: int
    ) -> AsyncIterator[MessagePage]:
        """Messages received in ``[since, before)``, newest first, one Graph
        page at a time, following ``@odata.nextLink`` until the end. The caller
        stops early by leaving the loop (its page budget)."""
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
        """Every message of one conversation in the folder (with its PDFs), or
        None when none is left (deleted or moved away)."""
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
        """Only non-inline PDFs under the size cap. The cap is what stops a
        mail-merge signature image or a 40MB scanned bundle being pulled into
        memory on every poll."""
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
