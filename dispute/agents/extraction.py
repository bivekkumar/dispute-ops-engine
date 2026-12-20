"""The extraction agent: a budgeted, tool-using loop for one conversation.

One conversation bundle in, a list of raw standard records out. The model is
given two tools — read a document's text, extract dispute records — and decides
which documents are worth reading, with which OCR strategy, whether a document
needs re-reading, and when it has enough to extract.

**What it is not allowed to decide.** It does not normalize, validate, filter,
dedupe, judge required-ness, or author field values. Those are the tenant
wrapper's, and they are deterministic on purpose. It also never touches a
mailbox, a cursor or a sink: scheduling and delivery stay outside, so no
irreversible write is ever downstream of a model's judgement.

**The deterministic floor runs first, every time.** Only a bundle that it
could not handle — OCR fell back or failed, an oversized document, many
documents, or zero records — reaches the model at all. Exhausting the
budget after that is not a failure either. If records
exist, they are returned. If not, the loop falls back to reading every document
with the default strategy and extracting once — through the same tool handlers,
in plain Python, no model involved. So the loop can only ever improve on the
plain pipeline, even when the model
has a bad day.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from dispute.llm import ChatProvider, ModelSpec, ToolCall
from dispute.tools import (
    EXTRACT_RECORDS,
    READ_DOCUMENT,
    RunState,
    ToolError,
    ToolFatalError,
    ToolInputError,
    ToolRegistry,
    ToolTransientError,
)

log = logging.getLogger(__name__)

#: More documents than this in one bundle counts as difficult.
MANY_DOCUMENTS = 6

#: The floor: read everything with the default strategy, extract once.
DeterministicFallback = Callable[[RunState], Awaitable[None]]


@dataclass(frozen=True)
class AgentBudget:
    """Hard ceilings for one conversation.

    Every one of these is a *stop*, not a warning. An agent loop without them
    can spend without bound on a single pathological document, and the failure
    mode is a bill rather than an exception — which is exactly the kind of thing
    nobody notices until the end of the month.

    ``max_calls_per_tool`` withdraws that one tool once reached rather than
    ending the run: twelve reads is no reason to stop the model extracting.
    """

    max_iterations: int = 8
    max_tool_calls: int = 16
    max_calls_per_tool: dict[str, int] = field(
        default_factory=lambda: {READ_DOCUMENT: 12, EXTRACT_RECORDS: 3}
    )
    wall_clock_seconds: float = 180.0
    max_cost_usd: float = 0.50


@dataclass(frozen=True)
class OrchestratorResult:
    records: list[dict[str, Any]]
    status: str  # completed | completed_truncated | fallback | deterministic | failed
    iterations: int
    tool_calls: int
    cost_usd: float
    model_id: str | None = None
    model_provider: str | None = None
    used_repair: bool = False
    limit_hit: str | None = None
    error: str | None = None
    difficulties: tuple[str, ...] = ()


async def run_conversation(
    *,
    provider: ChatProvider,
    model: ModelSpec,
    tools: ToolRegistry,
    state: RunState,
    system_prompt: str,
    user_prompt: str,
    budget: AgentBudget | None = None,
    fallback: DeterministicFallback | None = None,
) -> OrchestratorResult:
    budget = budget or AgentBudget()
    started = time.monotonic()
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    seen_calls: dict[str, dict[str, Any]] = {}
    consecutive_errors: dict[str, int] = {}
    disabled: set[str] = set()
    iterations = 0
    limit_hit: str | None = None

    while True:
        limit_hit = _budget_exceeded(budget, state, iterations, started)
        if limit_hit:
            break
        if EXTRACT_RECORDS in disabled and not state.extraction_ran:
            limit_hit = f"{EXTRACT_RECORDS}_unavailable"
            break

        iterations += 1
        turn = await provider.converse(
            model=model,
            messages=messages,
            tools=tools.to_openai_tools(exclude=frozenset(disabled)),
        )
        state.add_cost(turn.cost_usd)
        messages.append(turn.raw_message)

        if not turn.tool_calls:
            # Terminal only once extraction has actually happened. A model that
            # stops early without calling the extractor has produced nothing,
            # and its prose is not a substitute for the tool's typed output.
            if state.extraction_ran:
                return _result(state, "completed", iterations, limit_hit=None)
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"No records have been extracted yet. Call {EXTRACT_RECORDS} "
                        "with the documents you have read, then stop."
                    ),
                }
            )
            continue

        for call in turn.tool_calls:
            content = await _run_one_tool(
                call, tools, state, budget, seen_calls, consecutive_errors, disabled
            )
            messages.append(
                {"role": "tool", "tool_call_id": call.id, "content": json.dumps(content)}
            )

    return await _finish_on_budget(state, iterations, limit_hit, fallback)


async def _run_one_tool(
    call: ToolCall,
    tools: ToolRegistry,
    state: RunState,
    budget: AgentBudget,
    seen_calls: dict[str, dict[str, Any]],
    consecutive_errors: dict[str, int],
    disabled: set[str],
) -> dict[str, Any]:
    """Run one tool call and return whatever the model should see about it."""
    try:
        spec = tools.get(call.name)
    except ToolInputError as exc:
        return {"error": str(exc)}
    if call.name in disabled:
        return {"error": f"{call.name} is no longer available in this run."}

    fingerprint = _fingerprint(call)
    if fingerprint in seen_calls:
        # Repeating an identical call means the model is looping rather than
        # making progress; replaying the cached answer and saying so costs one
        # cheap turn instead of another document read.
        return {
            **seen_calls[fingerprint],
            "note": "You already made this exact call; the result is unchanged.",
        }

    state.note_tool_call(call.name)
    cap = budget.max_calls_per_tool.get(call.name)
    if cap is not None and state.calls_per_tool[call.name] >= cap:
        disabled.add(call.name)

    try:
        arguments = spec.parse_arguments(call.arguments)
        result = await spec.handler(arguments, state)
    except ToolFatalError:
        raise
    except (ToolInputError, ToolTransientError) as exc:
        count = consecutive_errors.get(call.name, 0) + 1
        consecutive_errors[call.name] = count
        if count >= 2:
            # Twice in a row means the model can't drive this tool. Removing it
            # and saying so is better than letting it spend the whole budget
            # rediscovering the same failure.
            disabled.add(call.name)
            return {
                "error": str(exc),
                "note": f"{call.name} failed repeatedly and is no longer available.",
            }
        return {"error": str(exc)}
    consecutive_errors[call.name] = 0
    seen_calls[fingerprint] = result
    if call.name in disabled:
        return {**result, "note": f"That was the last {call.name} call allowed in this run."}
    return result


def _fingerprint(call: ToolCall) -> str:
    try:
        canonical = json.dumps(json.loads(call.arguments or "{}"), sort_keys=True)
    except json.JSONDecodeError:
        canonical = call.arguments
    return hashlib.sha256(f"{call.name}:{canonical}".encode()).hexdigest()


def _budget_exceeded(
    budget: AgentBudget, state: RunState, iterations: int, started: float
) -> str | None:
    if iterations >= budget.max_iterations:
        return "max_iterations"
    if state.tool_calls_made >= budget.max_tool_calls:
        return "max_tool_calls"
    if state.cost_usd >= budget.max_cost_usd:
        return "max_cost_usd"
    if time.monotonic() - started >= budget.wall_clock_seconds:
        return "wall_clock_seconds"
    return None


async def _finish_on_budget(
    state: RunState,
    iterations: int,
    limit_hit: str | None,
    fallback: DeterministicFallback | None,
) -> OrchestratorResult:
    if state.extraction_ran and (state.records or fallback is None):
        log.warning("orchestrator hit %s after extracting; returning that result", limit_hit)
        return _result(state, "completed_truncated", iterations, limit_hit=limit_hit)

    if fallback is None:
        return _result(state, "failed", iterations, limit_hit=limit_hit, error=f"hit {limit_hit}")

    log.warning("orchestrator hit %s with nothing extracted; running the floor", limit_hit)
    try:
        await fallback(state)
    except Exception as exc:  # noqa: BLE001 - the floor failing is the run failing
        return _result(state, "failed", iterations, limit_hit=limit_hit, error=str(exc))
    return _result(state, "fallback", iterations, limit_hit=limit_hit)


def _result(
    state: RunState,
    status: str,
    iterations: int,
    *,
    limit_hit: str | None,
    error: str | None = None,
) -> OrchestratorResult:
    return OrchestratorResult(
        records=list(state.records),
        status=status,
        iterations=iterations,
        tool_calls=state.tool_calls_made,
        cost_usd=state.cost_usd,
        model_id=state.model_id,
        model_provider=state.model_provider,
        used_repair=state.used_repair,
        limit_hit=limit_hit,
        error=error,
        difficulties=tuple(sorted(state.difficulties)),
    )


# --------------------------------------------------------------------------
# The floor, and the modes built on it
# --------------------------------------------------------------------------


def deterministic_floor(tools: ToolRegistry, document_ids: Sequence[str]) -> DeterministicFallback:
    """Read every document with ``strategy=auto``, then extract once from
    everything that was readable — via the same tool handlers the model uses,
    so the floor and the loop can never disagree about what a tool does."""

    async def floor(state: RunState) -> None:
        read = tools.get(READ_DOCUMENT)
        readable: list[str] = []
        for position, doc_id in enumerate(document_ids, start=1):
            try:
                await read.handler(read.params.model_validate({"doc_id": doc_id}), state)
            except (ToolInputError, ToolTransientError) as exc:
                # Kinds and position only: the document id is the Graph message
                # and attachment id, and the message repeats it.
                cause = exc.__cause__
                log.warning(
                    "floor could not read document %d of %d: %s%s",
                    position,
                    len(document_ids),
                    type(exc).__name__,
                    f" ({type(cause).__name__})" if cause is not None else "",
                )
                state.difficulties.add("ocr_failed")
                continue
            readable.append(doc_id)
        extract = tools.get(EXTRACT_RECORDS)
        await extract.handler(extract.params.model_validate({"document_ids": readable}), state)

    return floor


def is_difficult(state: RunState, *, document_count: int) -> bool:
    return bool(state.difficulties) or document_count > MANY_DOCUMENTS or not state.records


async def orchestrate(
    *,
    provider: ChatProvider,
    model: ModelSpec,
    tools: ToolRegistry,
    state: RunState,
    document_ids: Sequence[str],
    system_prompt: str,
    user_prompt: str,
    budget: AgentBudget | None = None,
) -> OrchestratorResult:
    """Deterministic path first; the agent loop only when it wasn't enough.

    Most bundles are one email and one readable PDF, and for those the floor
    already produced the right answer — handing them to a model would buy
    nothing and cost several round trips. The loop earns its cost on the rest:
    OCR that fell back or failed, an oversized document, an unusual number of
    attachments, or an extraction that came back empty.
    """
    try:
        await deterministic_floor(tools, document_ids)(state)
    except ToolError as exc:
        # Fatal means no second attempt would help either. Anything else is
        # itself the signal that this bundle is worth the model's time.
        if isinstance(exc, ToolFatalError):
            raise
        state.difficulties.add("floor_failed")

    if not is_difficult(state, document_count=len(document_ids)):
        return _result(state, "deterministic", iterations=0, limit_hit=None)

    return await run_conversation(
        provider=provider,
        model=model,
        tools=tools,
        state=state,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        budget=budget,
        fallback=None,  # the floor already ran; its records are the fallback
    )
