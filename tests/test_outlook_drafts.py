"""Draft saving against a fake Graph: it creates drafts and never sends."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from dispute.config import OutlookSettings
from dispute.outlook import GRAPH_BASE_URL, OutlookClient, OutlookError


def save(handler):
    """Save a draft against a fake Microsoft server."""
    async def go():
        """The async part of save()."""
        client = OutlookClient(
            OutlookSettings(mailbox="disputes@example.test"), max_attachment_bytes=1
        )
        client._token = "test-token"
        await client.aclose()
        client._client = httpx.AsyncClient(
            base_url=GRAPH_BASE_URL, transport=httpx.MockTransport(handler)
        )
        async with client:
            return await client.save_reply_draft(
                message_id="m1", conversation_id="c'1", body="Hello <team>\nRegards"
            )

    return asyncio.run(go())


def test_creates_an_escaped_reply_draft():
    """A draft is created safely and nothing is sent."""
    requests: list[httpx.Request] = []

    def handler(request):
        """Fake server: no draft yet, then accept the new one."""
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"value": []})
        return httpx.Response(201, json={"id": "draft"})

    assert save(handler) == "saved"
    assert requests[0].url.params["$filter"] == "conversationId eq 'c''1'"
    assert requests[1].url.path.endswith("/messages/m1/createReply")
    content = json.loads(requests[1].content)["message"]["body"]["content"]
    assert content == "Hello &lt;team&gt;<br>Regards"
    assert not any("send" in r.url.path.lower() for r in requests)


def test_existing_draft_is_left_alone():
    """No second draft is created."""
    methods: list[str] = []

    def handler(request):
        """Fake server: a draft already exists."""
        methods.append(request.method)
        return httpx.Response(200, json={"value": [{"id": "old"}]})

    assert save(handler) == "exists"
    assert methods == ["GET"]


def test_missing_permission_is_reported():
    """A missing permission gives a clear error."""
    def handler(request):
        """Fake server: refuse the save."""
        if request.method == "GET":
            return httpx.Response(200, json={"value": []})
        return httpx.Response(403)

    with pytest.raises(OutlookError, match="Mail.ReadWrite"):
        save(handler)
