"""The ways the agents talk to the AI model, all through LangChain.

Each one passes the text through the security gate first.
"""

from __future__ import annotations

from typing import Any

import openai
from langchain.agents.middleware import wrap_model_call
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from app.config import Settings
from app.shared.security import Gate, check_image

# What the supervisor "says" when the model's answer could not be used.
UNUSABLE = "unusable answer"


def chat_model(name: str, settings: Settings) -> ChatOpenAI:
    """Create the LangChain chat model. Tests replace this function with a fake."""
    return ChatOpenAI(
        model=name,
        temperature=0,
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key or "unset",
        max_retries=2,
    )


async def ask[Answer: BaseModel](
    gate: Gate,
    settings: Settings,
    model: str,
    answer_type: type[Answer],
    system: str,
    text: str,
    image_url: str | None = None,
) -> Answer:
    """Ask one question and get the answer back in a fixed shape.

    ``image_url`` adds a picture of a page (used to read scans).
    """
    content: Any = gate.clean(text)
    if image_url:
        check_image(image_url)
        content = [{"type": "text", "text": content}, {"type": "image_url", "image_url": {"url": image_url}}]
    # "strict" makes the model follow the shape exactly.
    model_with_shape = chat_model(model, settings).with_structured_output(
        answer_type, method="json_schema", strict=True
    )
    answer = await model_with_shape.ainvoke([SystemMessage(gate.add_note(system)), HumanMessage(content)])
    # Put the hidden personal data back into the answer.
    return answer_type.model_validate(gate.restore(answer.model_dump()))


async def ask_with_tools(
    gate: Gate, settings: Settings, model: str, tools: list[BaseTool], messages: list[BaseMessage]
) -> AIMessage:
    """One agent turn: the model may answer, or ask to use a tool."""
    safe: list[BaseMessage] = []
    for message in messages:
        if isinstance(message, HumanMessage | ToolMessage):
            message = message.model_copy(update={"content": gate.clean(str(message.content))})
        safe.append(message)
    # The first message is the instructions; add the note about placeholders.
    safe[0] = SystemMessage(gate.add_note(str(safe[0].content)))
    llm = chat_model(model, settings)
    answer = await (llm.bind_tools(tools) if tools else llm).ainvoke(safe)
    # A garbled tool request cannot be answered and would break the next turn: drop it.
    return answer.model_copy(update={"invalid_tool_calls": [], "additional_kwargs": {}})


def gate_middleware(gate: Gate):
    """The security gate for a LangChain agent: it runs around every model call."""

    @wrap_model_call
    async def through_the_gate(request, handler):
        """Clean what goes in, and catch answers that cannot be used."""
        safe = [
            m.model_copy(update={"content": gate.clean(str(m.content))})
            if isinstance(m, HumanMessage | ToolMessage)
            else m
            for m in request.messages
        ]
        # The note about placeholders goes after cleaning, which creates them.
        system = request.system_message
        if system is not None:
            system = SystemMessage(gate.add_note(str(system.content)))
        # One tool at a time, so the reply can use what extraction found.
        settings = {**request.model_settings, "parallel_tool_calls": False}
        request = request.override(messages=safe, system_message=system, model_settings=settings)
        try:
            response = await handler(request)
        except (ValueError, openai.LengthFinishReasonError):
            return AIMessage(UNUSABLE)
        if any(m.invalid_tool_calls for m in response.result if isinstance(m, AIMessage)):
            return AIMessage(UNUSABLE)
        return response

    return through_the_gate
