"""One full run with the real LangChain model, against a fake OpenAI server."""

from __future__ import annotations

import asyncio
import json

import httpx
from conftest import OWN_ACCOUNT, conversation, record
from langchain_openai import ChatOpenAI

from app.pipeline import run_thread
from app.shared import llm


def test_real_langchain_requests(settings, monkeypatch):
    """Check what really goes over the wire for each agent, including the tool loop."""
    requests = []
    good = record(utr="111111111111", bank_account_number=OWN_ACCOUNT)

    def server(request):
        """Answer like the OpenAI API would."""
        body = json.loads(request.content)
        requests.append(body)
        shape = body.get("response_format", {}).get("json_schema", {}).get("name")
        names = [t["function"]["name"] for t in body.get("tools", [])]
        done = sum(m["role"] == "tool" for m in body["messages"])
        message = {"role": "assistant", "content": None}
        if "draft_reply" in names:
            # The supervisor: extract, then reply, then stop.
            if done < 2:
                name = ["extract_disputes", "draft_reply"][done]
                call = {"name": name, "arguments": "{}"}
                message["tool_calls"] = [{"id": f"s{done}", "type": "function", "function": call}]
            else:
                message["content"] = "done"
        elif shape == "Disputes":
            first = sum("read_with_vision" in str(r.get("tools")) for r in requests) == 0
            message["content"] = json.dumps({"disputes": [record()] if first else [good]})
        elif shape == "Transcript":
            message["content"] = json.dumps({"text": "UTR 111111111111"})
        elif shape == "Draft":
            message["content"] = json.dumps({"body": "Noted."})
        elif not done:
            call = {"name": "read_with_vision", "arguments": '{"document_number": 0}'}
            message["tool_calls"] = [{"id": "t1", "type": "function", "function": call}]
        else:
            message["content"] = "done"
        choice = {"index": 0, "message": message, "finish_reason": "stop"}
        return httpx.Response(
            200, json={"id": "1", "object": "chat.completion", "created": 0, "model": "m", "choices": [choice]}
        )

    def fake_model(name, _settings):
        """The real class, talking to the fake server."""
        client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        return ChatOpenAI(model=name, api_key="test", base_url="http://test/v1", http_async_client=client)

    monkeypatch.setattr(llm, "chat_model", fake_model)

    result, _ = asyncio.run(run_thread(conversation(), settings))

    assert result.error is None
    assert result.records[0]["utrRrn"] == "111111111111"
    assert result.draft_reply == "Noted."
    assert all(r["response_format"]["json_schema"]["strict"] for r in requests if "response_format" in r)
    tools = {t["function"]["name"]: t["function"] for r in requests for t in r.get("tools", [])}
    # LangGraph fills in the state; the supervisor gives no arguments at all.
    assert tools["extract_disputes"]["parameters"]["properties"] == {}
    assert tools["draft_reply"]["parameters"]["properties"] == {}
    assert all(r["parallel_tool_calls"] is False for r in requests if "draft_reply" in str(r.get("tools")))
    tool = tools["read_with_vision"]
    # The model may only choose the document; LangGraph fills in everything else.
    assert list(tool["parameters"]["properties"]) == ["document_number"]
