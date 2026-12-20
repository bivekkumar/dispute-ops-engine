"""Model-gateway configuration: which model to call, and how to ask it for
structured output.

This is deliberately separate from anything tenant-behavioural. A ``ModelSpec``
says "call this model id, in this structured-output mode"
— it says nothing about what to extract or what to do with the result. That
split is what lets the model gateway (``adapters/models/``), the OCR chain
(``services/text_extraction/``) and the eval harness (``evals/``) all
depend on it without depending on each other.

Every model here has ``extra="forbid"``: a typo in a client's YAML must fail at
boot (or at ``POST /tenants/{slug}/validate``), never silently at 3am.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

import openai
from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict, ValidationError

StructuredOutputMode = Literal["json_schema", "tool_call", "prompt_json"]


class _Strict(BaseModel):
    """Base for every config model: unknown keys are a boot-time error."""

    model_config = ConfigDict(extra="forbid")


class ModelSpec(_Strict):
    id: str  # e.g. "gpt-4o", "gpt-4o-mini"
    temperature: float = 0
    max_tokens: int | None = None
    structured_output: StructuredOutputMode = "json_schema"


class ChatProviderError(Exception):
    """Base class for model-gateway errors."""


class StructuredOutputError(ChatProviderError):
    """The model's response could not be parsed into the requested schema.

    Carries the raw text so a caller can log it, show it to an operator, or
    feed it into a repair pass — this adapter does not decide which.
    """

    def __init__(self, message: str, *, raw_text: str, cause: Exception | None = None) -> None:
        super().__init__(message)
        self.raw_text = raw_text
        self.__cause__ = cause


class OutputTruncatedError(StructuredOutputError):
    """The response stopped at the model's output token limit
    (``finish_reason == "length"``), so its JSON is cut off. A repair pass
    cannot fix that; only a smaller input can."""


class InputTooLargeError(ChatProviderError):
    """The request is over the model's context window
    (``context_length_exceeded``). Only a smaller input can fix that."""


@dataclass(frozen=True)
class ImagePart:
    mime_type: str
    data: bytes


@dataclass(frozen=True)
class StructuredResult:
    data: dict[str, Any]  # parsed JSON, already validated against the schema
    raw_text: str
    model: str  # the model id the gateway actually resolved to
    provider: str | None = None  # resolved serving provider, if the gateway reports one
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost_usd: float | None = None  # measured cost from the gateway, if reported


@dataclass(frozen=True)
class ToolCall:
    """One tool the model asked for, on one turn."""

    id: str  # the provider's own id; the tool result must echo it back
    name: str
    arguments: str  # raw JSON as the model emitted it — parsed by the caller,
    # which owns the schema and therefore owns the error


@dataclass(frozen=True)
class AssistantTurn:
    """Exactly one assistant reply: either tool calls, or a final message.

    ``raw_message`` is the provider's own message object, kept verbatim so the
    caller can append it to the transcript unchanged. Reconstructing it would
    mean re-deriving the ``tool_call_id`` pairing that tool results depend on,
    and getting that subtly wrong produces a conversation the model silently
    misreads rather than an error.
    """

    content: str | None
    tool_calls: tuple[ToolCall, ...]
    finish_reason: str | None
    raw_message: dict[str, Any]
    model: str
    provider: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost_usd: float | None = None


@runtime_checkable
class ChatProvider(Protocol):
    async def structured(
        self,
        *,
        model: ModelSpec,
        system_prompt: str,
        user_content: str,
        schema: type[BaseModel],
        images: list[ImagePart] = (),  # type: ignore[assignment]
    ) -> StructuredResult: ...

    async def converse(
        self,
        *,
        model: ModelSpec,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
    ) -> AssistantTurn:
        """One turn of a tool-using conversation.

        Deliberately *one* turn: no loop, no tool execution, no retry. Which
        tools exist, what they do, how many turns are allowed and what to do
        with a failure are all policy, and policy lives a layer up — the same
        boundary ``structured`` draws by not owning the repair pass.
        """
        ...


# --------------------------------------------------------------------------
# Structured-output parsing — shared by every OpenAI-compatible call shape
# --------------------------------------------------------------------------


def build_request_kwargs(*, model: ModelSpec, schema: type[BaseModel]) -> dict[str, Any]:
    """The chat-completion request fields specific to ``model.structured_output``.
    Merged into the base request by the caller."""
    if model.structured_output == "json_schema":
        return {
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "schema": schema.model_json_schema(),
                    "strict": True,
                },
            }
        }
    if model.structured_output == "tool_call":
        return {
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "extract",
                        "description": "Return the extracted structured data.",
                        "parameters": schema.model_json_schema(),
                    },
                }
            ],
            "tool_choice": {"type": "function", "function": {"name": "extract"}},
        }
    if model.structured_output == "prompt_json":
        return {}  # the prompt itself instructs the model to emit JSON
    raise ValueError(f"unknown structured_output mode: {model.structured_output!r}")


def extract_structured_text(response_message: Any, *, mode: str) -> str:
    """Pull the raw JSON text out of a chat-completion response message,
    per the structured-output mode that produced it."""
    if mode == "tool_call":
        tool_calls = getattr(response_message, "tool_calls", None) or []
        if not tool_calls:
            raise StructuredOutputError(
                "model returned no tool call", raw_text=str(response_message.content)
            )
        return str(tool_calls[0].function.arguments)
    content = response_message.content
    if content is None:
        raise StructuredOutputError("model returned empty content", raw_text="")
    return str(content)


def parse_structured_output(raw_text: str, schema: type[BaseModel]) -> BaseModel:
    """Parse and validate raw model output against ``schema``. Tolerates a
    markdown code fence around the JSON, which prompt_json-mode models (and
    the occasional json_schema-mode one) still sometimes add."""
    text = raw_text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.removeprefix("json")
        text = text.strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StructuredOutputError(
            f"model output was not valid JSON: {exc}", raw_text=raw_text, cause=exc
        ) from exc
    try:
        return schema.model_validate(payload)
    except ValidationError as exc:
        raise StructuredOutputError(
            f"model output did not match the schema: {exc}", raw_text=raw_text, cause=exc
        ) from exc


def image_part_to_content(image: ImagePart) -> dict[str, Any]:
    encoded = base64.b64encode(image.data).decode("ascii")
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{image.mime_type};base64,{encoded}"},
    }


if TYPE_CHECKING:
    from dispute.config import Settings


class OpenAICompatibleChatProvider(ChatProvider):
    """Talks to any OpenAI-compatible ``/chat/completions`` endpoint."""

    def __init__(self, *, base_url: str, api_key: str | None) -> None:
        self._client = AsyncOpenAI(
            base_url=base_url,
            api_key=api_key or "unset",  # the SDK requires a non-empty string even when unused
        )

    async def structured(
        self,
        *,
        model: ModelSpec,
        system_prompt: str,
        user_content: str,
        schema: type[BaseModel],
        images: list[ImagePart] = (),  # type: ignore[assignment]
    ) -> StructuredResult:
        user_message: dict[str, object]
        if images:
            parts: list[dict[str, object]] = [{"type": "text", "text": user_content}]
            parts.extend(image_part_to_content(img) for img in images)
            user_message = {"role": "user", "content": parts}
        else:
            user_message = {"role": "user", "content": user_content}

        kwargs: dict[str, object] = {
            "model": model.id,
            "temperature": model.temperature,
            "messages": [{"role": "system", "content": system_prompt}, user_message],
            **build_request_kwargs(model=model, schema=schema),
        }
        if model.max_tokens is not None:
            kwargs["max_tokens"] = model.max_tokens

        # kwargs is built dynamically (structured-output shape varies by
        # mode, max_tokens is conditional), which defeats the
        # SDK's @overload-based typing for create() — a known limitation
        # when the request is assembled rather than written out literally.
        try:
            response = await self._client.chat.completions.create(**kwargs)  # type: ignore[call-overload]
        except openai.BadRequestError as exc:
            if getattr(exc, "code", None) == "context_length_exceeded":
                raise InputTooLargeError(
                    f"request over the context window of {model.id}"
                ) from exc
            raise

        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise OutputTruncatedError(
                f"{model.id} stopped at its output token limit",
                raw_text=str(getattr(choice.message, "content", None) or ""),
            )
        raw_text = extract_structured_text(choice.message, mode=model.structured_output)
        parsed = parse_structured_output(raw_text, schema)

        usage = getattr(response, "usage", None)
        return StructuredResult(
            data=parsed.model_dump(mode="json"),
            raw_text=raw_text,
            model=getattr(response, "model", model.id),
            provider=getattr(response, "provider", None),
            prompt_tokens=getattr(usage, "prompt_tokens", None) if usage is not None else None,
            completion_tokens=(
                getattr(usage, "completion_tokens", None) if usage is not None else None
            ),
        )

    async def converse(
        self,
        *,
        model: ModelSpec,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
    ) -> AssistantTurn:
        kwargs: dict[str, object] = {
            "model": model.id,
            "temperature": model.temperature,
            "messages": messages,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice
        if model.max_tokens is not None:
            kwargs["max_tokens"] = model.max_tokens

        response = await self._client.chat.completions.create(**kwargs)  # type: ignore[call-overload]

        choice = response.choices[0]
        message = choice.message
        tool_calls = tuple(
            ToolCall(id=tc.id, name=tc.function.name, arguments=tc.function.arguments)
            for tc in (getattr(message, "tool_calls", None) or [])
        )

        usage = getattr(response, "usage", None)
        return AssistantTurn(
            content=message.content,
            tool_calls=tool_calls,
            finish_reason=choice.finish_reason,
            # `model_dump` keeps the provider's own message shape, including
            # tool_call ids, so the caller can append it to the transcript
            # verbatim rather than rebuilding it.
            raw_message=message.model_dump(exclude_none=True),
            model=getattr(response, "model", model.id),
            provider=getattr(response, "provider", None),
            prompt_tokens=getattr(usage, "prompt_tokens", None) if usage is not None else None,
            completion_tokens=(
                getattr(usage, "completion_tokens", None) if usage is not None else None
            ),
        )


def build_openai_compatible_provider(settings: Settings) -> OpenAICompatibleChatProvider:
    return OpenAICompatibleChatProvider(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
    )
