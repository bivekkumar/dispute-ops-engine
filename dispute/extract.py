"""Record extraction: one structured-output call that turns a conversation's
text into a list of standard dispute records (plus the tenant's extra
fields), with a single repair pass on a schema failure. A conversation too
large for one call (input over the context window, or records over the
output limit) is extracted in parts and merged (``extract_conversation``).

The result is already flat — ``to_storage_dict`` runs here — so nothing
downstream of this module ever sees the nested ``Extracted[T]`` wire shape.

What this module does not do: normalize, validate, filter, derive or dedupe.
Those are the tenant wrapper's, run by ``dispute.tenants.pipeline``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from dispute.llm import (
    ChatProvider,
    InputTooLargeError,
    ModelSpec,
    OutputTruncatedError,
    StructuredOutputError,
)
from dispute.models import ConversationBundle, ExtractionSchema, StandardDisputeRecord

log = logging.getLogger("dispute.extract")


class ExtractionError(Exception):
    """Both the extract model and the repair model (if configured) failed
    to produce output matching the tenant's schema. Carries enough detail
    to become a trace event and a ``dispute_llm_schema_failures_total``
    increment — never swallowed silently."""


class ExtractionTooLarge(ExtractionError):
    """The input was over the model's context window, or the output hit its
    token limit. Fixed by extracting from smaller parts,
    never by a repair pass."""


@dataclass(frozen=True)
class ExtractionResult:
    records: list[dict[str, Any]]  # flat: standard fields, *_raw companions, tenant extras
    model_id: str
    model_provider: str | None
    used_repair: bool
    cost_usd: float | None = None
    #: Requests the result was merged from: 1 = the whole conversation at once.
    parts: int = 1


@dataclass(frozen=True)
class LabelledText:
    """One document's text as the extractor should see it."""

    label: str
    text: str


def assemble_context(bundle: ConversationBundle, documents: Sequence[LabelledText]) -> str:
    """Every message body in order, then every document's text, each
    labelled — the whole conversation as one block of text."""
    lines = [f"conversationId = {bundle.conversation_id}", "", "Email Body:"]
    lines.extend(m.body for m in bundle.messages)
    lines.append("")
    lines.append("Documents:")
    for index, doc in enumerate(documents, start=1):
        lines.append(f"--- Attachment {index}: {doc.label} ---")
        lines.append(doc.text)
    return "\n".join(lines)


def _flatten(schema: ExtractionSchema, data: dict[str, Any]) -> list[dict[str, Any]]:
    envelope = schema.envelope_model.model_validate(data)
    records: list[StandardDisputeRecord] = envelope.disputes  # type: ignore[attr-defined]
    return [record.to_storage_dict() for record in records]


async def extract_records(
    provider: ChatProvider,
    *,
    schema: ExtractionSchema,
    extract_model: ModelSpec,
    repair_model: ModelSpec | None,
    system_prompt: str,
    user_content: str,
) -> ExtractionResult:
    tenant = schema.tenant_slug
    try:
        result = await provider.structured(
            model=extract_model,
            system_prompt=system_prompt,
            user_content=user_content,
            schema=schema.envelope_model,
        )
        used_repair = False
    except (OutputTruncatedError, InputTooLargeError) as too_large:
        raise ExtractionTooLarge(f"tenant {tenant!r}: {too_large}") from too_large
    except StructuredOutputError as first_error:
        if repair_model is None:
            raise ExtractionError(
                f"tenant {tenant!r}: the extract model produced invalid output and no "
                f"repair model is configured: {first_error}"
            ) from first_error

        repair_content = (
            f"{user_content}\n\n"
            f"--- Your previous response (invalid) ---\n{first_error.raw_text}\n\n"
            f"--- Why it was rejected ---\n{first_error}\n\n"
            f"Return ONLY corrected JSON in the exact required shape."
        )
        try:
            result = await provider.structured(
                model=repair_model,
                system_prompt=system_prompt,
                user_content=repair_content,
                schema=schema.envelope_model,
            )
        except (OutputTruncatedError, InputTooLargeError) as too_large:
            raise ExtractionTooLarge(f"tenant {tenant!r}: repair: {too_large}") from too_large
        except StructuredOutputError as second_error:
            raise ExtractionError(
                f"tenant {tenant!r}: extract and repair models both failed to produce "
                f"valid output: {second_error}"
            ) from second_error
        used_repair = True
    return ExtractionResult(
        records=_flatten(schema, result.data),
        model_id=result.model,
        model_provider=result.provider,
        used_repair=used_repair,
        cost_usd=result.cost_usd,
    )


# --- chunked extraction ---
#: Characters per token for the input estimate (no tokenizer is installed).
#: English prose runs ~4, digit-heavy tables ~2.5-3: 3 leans towards
#: splitting, and a context-window rejection is still caught and split.
CHARS_PER_TOKEN = 3
#: In a part without them, how much of the message bodies and of a document's
#: opening is repeated as context, for values shared by every transaction.
CONTEXT_BODY_CHARS = 4_000
CONTEXT_OPENING_CHARS = 1_500
#: A single slice shorter than twice this that is still too large is not
#: halved again: the extraction fails (and the thread is retried later).
MIN_PART_CHARS = 2_000


@dataclass(frozen=True)
class ChunkSettings:
    #: Estimated input tokens above which the conversation is split up front.
    max_input_tokens: int = 100_000
    #: Target size of one part, in estimated tokens. Small on purpose: a part
    #: of a dense table must also fit its records in the model's output.
    chunk_tokens: int = 8_000
    #: Parts sent to the model at the same time.
    concurrency: int = 3


def estimate_tokens(text: str) -> int:
    return -(-len(text) // CHARS_PER_TOKEN)


@dataclass(frozen=True)
class _Piece:
    """A slice of one source: the message bodies (``source`` 0) or attachment
    number ``source`` (1-based, as ``assemble_context`` numbers them)."""

    source: int
    text: str
    first: bool  # starts at the beginning of its source
    last: bool  # ends at the end of its source


def _lines(text: str, max_chars: int) -> list[str]:
    """The lines of ``text``; only a line longer than ``max_chars`` is cut."""
    out: list[str] = []
    for line in text.split("\n"):
        if len(line) <= max_chars:
            out.append(line)
        else:
            out.extend(line[i : i + max_chars] for i in range(0, len(line), max_chars))
    return out


def _split(piece: _Piece, max_chars: int) -> list[_Piece]:
    """Cut ``piece`` at line breaks into slices of at most ``max_chars``."""
    groups: list[list[str]] = [[]]
    size = 0
    for line in _lines(piece.text, max_chars):
        if groups[-1] and size + len(line) + 1 > max_chars:
            groups.append([])
            size = 0
        groups[-1].append(line)
        size += len(line) + 1
    last = len(groups) - 1
    return [
        _Piece(piece.source, "\n".join(g), piece.first and i == 0, piece.last and i == last)
        for i, g in enumerate(groups)
    ]


def _plan(
    bundle: ConversationBundle, documents: Sequence[LabelledText], max_chars: int
) -> list[list[_Piece]]:
    """Slices of the bodies and every document, in order, packed into parts
    of at most ``max_chars`` (small documents share a part)."""
    sources = [(0, "\n".join(m.body for m in bundle.messages))]
    sources += [(i, doc.text) for i, doc in enumerate(documents, start=1)]
    parts: list[list[_Piece]] = []
    size = 0
    for source, text in sources:
        if not text.strip():
            continue
        for piece in _split(_Piece(source, text, True, True), max_chars):
            if parts and size + len(piece.text) <= max_chars:
                parts[-1].append(piece)
                size += len(piece.text)
            else:
                parts.append([piece])
                size = len(piece.text)
    return parts


def _halve(part: list[_Piece]) -> list[list[_Piece]] | None:
    """Two (or a few) smaller parts covering ``part``, or ``None`` when it
    is a single slice too small to cut further."""
    if len(part) > 1:
        half, size, cut = sum(len(p.text) for p in part) / 2, 0, 1
        for cut, piece in enumerate(part[:-1], start=1):
            size += len(piece.text)
            if size >= half:
                break
        return [part[:cut], part[cut:]]
    (piece,) = part
    if len(piece.text) < 2 * MIN_PART_CHARS:
        return None
    return [[p] for p in _split(piece, len(piece.text) // 2 + 1)]


_PART_NOTE = (
    "This conversation is too long for one request, so it is sent in parts and this "
    "is one of them. Extract records only from the section 'Part to extract'. The "
    "'Context' section repeats the start of the emails and of the documents so that "
    "values shared by every transaction (FIR number, police station, officer, "
    "acknowledgement number) can be filled in; never create a record from the "
    "Context section alone."
)


def render_part(
    bundle: ConversationBundle, documents: Sequence[LabelledText], part: Sequence[_Piece]
) -> str:
    """One part as the extractor sees it: the note, context for anything that
    does not start in this part, then the slices to extract from."""
    lines = [f"conversationId = {bundle.conversation_id}", "", _PART_NOTE]
    starts = {p.source for p in part if p.first}
    context: list[str] = []
    bodies = "\n".join(m.body for m in bundle.messages)
    if 0 not in starts and bodies.strip():
        context += ["Email Body (start):", bodies[:CONTEXT_BODY_CHARS]]
    for source in sorted({p.source for p in part if p.source} - starts):
        doc = documents[source - 1]
        context += [
            f"--- Start of attachment {source}: {doc.label} ---",
            doc.text[:CONTEXT_OPENING_CHARS],
        ]
    if context:
        lines += ["", "Context:", *context]
    lines += ["", "Part to extract:"]
    for p in part:
        where = (
            "" if p.first and p.last
            else " (beginning)" if p.first
            else " (end)" if p.last
            else " (middle)"
        )
        if p.source == 0:
            lines += [f"Email Body{where}:", p.text]
        else:
            lines += [f"--- Attachment {p.source}: {documents[p.source - 1].label}{where} ---", p.text]
    return "\n".join(lines)


ExtractOne = Callable[[str], Awaitable[ExtractionResult]]


async def extract_conversation(
    bundle: ConversationBundle,
    documents: Sequence[LabelledText],
    extract_one: ExtractOne,
    *,
    chunking: ChunkSettings | None = None,
) -> ExtractionResult:
    """Extract from the whole conversation in one request when it fits (the
    normal case, unchanged). When the input is estimated over the budget, or
    the one request comes back too large (input or output), extract from
    parts instead and merge their records in order. A part that is still too
    large is halved again. Any part failing fails the whole extraction: a
    result is never returned with a part silently missing."""
    chunking = chunking or ChunkSettings()
    whole = assemble_context(bundle, documents)
    estimated = estimate_tokens(whole)
    why = "over the input budget"
    if estimated <= chunking.max_input_tokens:
        try:
            return await extract_one(whole)
        except ExtractionTooLarge as exc:
            why = type(exc.__cause__).__name__ if exc.__cause__ else "too large"

    parts = _plan(bundle, documents, chunking.chunk_tokens * CHARS_PER_TOKEN)
    if not parts:
        raise ExtractionTooLarge("too large, and there is no text to split")
    if len(parts) == 1 and estimated <= chunking.max_input_tokens:
        # It was already sent whole and came back too large: start smaller.
        parts = _halve(parts[0]) or parts
    log.info(
        "conversation split into %d parts for extraction (about %d input tokens, %s)",
        len(parts),
        estimated,
        why,
    )
    semaphore = asyncio.Semaphore(max(1, chunking.concurrency))

    async def run(part: list[_Piece]) -> list[ExtractionResult]:
        async with semaphore:
            try:
                return [await extract_one(render_part(bundle, documents, part))]
            except ExtractionTooLarge as exc:
                too_large = exc
        halves = _halve(part)
        if halves is None:
            raise ExtractionTooLarge(
                f"a part of {len(part[0].text)} characters is still too large"
            ) from too_large
        results: list[ExtractionResult] = []
        for half in halves:
            results += await run(half)
        return results

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(run(part)) for part in parts]
    except BaseExceptionGroup as failed:
        error: BaseException = failed
        while isinstance(error, BaseExceptionGroup):
            error = error.exceptions[0]
        raise error from None
    results = [result for task in tasks for result in task.result()]
    costs = [r.cost_usd for r in results if r.cost_usd is not None]
    return ExtractionResult(
        records=[record for r in results for record in r.records],
        model_id=results[0].model_id,
        model_provider=results[0].model_provider,
        used_repair=any(r.used_repair for r in results),
        cost_usd=sum(costs) if costs else None,
        parts=len(results),
    )


_MAX_BODY_CHARS_IN_OVERVIEW = 4000


def render_extraction_prompt(schema: ExtractionSchema) -> str:
    return "\n".join(
        [
            "You extract structured dispute records from Indian cyber-fraud documents: "
            "police FIRs, NCRP complaint acknowledgements, bank and nodal-officer "
            "requests to hold or release funds.",
            "",
            "Return one entry in `disputes` per distinct transaction. A document listing "
            "several transactions (several UTRs, or several layers) yields several entries. "
            "A conversation with no dispute in it yields an empty list.",
            "",
            "Rules:",
            "- Copy identifiers (UTR, FIR number, account numbers, IFSC) exactly as written. "
            "Never invent, complete or reformat them.",
            "- A value that does not appear in the text is null. Do not guess.",
            "- For amounts, dates and layer, `raw` is the text exactly as it appears and "
            "`value` is your parse of it (a number, an ISO YYYY-MM-DD date, an integer). "
            "If a value is absent, both are null; if present but unparseable, keep `raw` "
            "and set `value` to null.",
            "- Values that apply to every transaction in the document (the FIR number, "
            "the police station, the officer) are repeated on every entry.",
            "",
            schema.field_docs,
        ]
    )


ORCHESTRATOR_SYSTEM_PROMPT = """\
You coordinate extraction of dispute records from one conversation (an email \
thread, a WhatsApp chat, or an upload) and its attached documents.

You have two tools:
- read_document: get a document's text. `strategy` is "auto" (the text already \
extracted when the document arrived, or the tenant's normal OCR chain if there is \
none), or a specific OCR strategy to re-read it with. You see a preview and a \
character count, never the whole text.
- extract_dispute_records: run the record extractor over the message bodies and \
the documents you name. It returns how many records it found and which key fields \
each one has.

What you decide:
- which documents are worth reading (skip signatures, logos, unrelated files);
- whether a document's text is usable, or garbled enough to re-read with another \
strategy (vision_llm reads scanned pages; it costs money per page, so use it only \
when the preview is clearly unusable or empty);
- whether to read the rest of a scanned document whose preview shows \
`pages_left_out` > 0: call read_document again with first_page/last_page for the \
next pages; the text already read is kept, not replaced;
- when you have enough to extract, and whether a result with zero records, or \
records missing their UTR, is worth one more attempt after re-reading something.

What you do not decide: field values, formats, which records are valid, or which \
ones to keep. Never state field values yourself — the extractor's output is the \
only output that counts.

Typical run: read the documents, call extract_dispute_records once with every \
document that has usable text, then reply with a one-line summary and no tool calls. \
Stop as soon as extraction has succeeded; do not re-extract without a reason."""


@dataclass(frozen=True)
class DocumentSummary:
    doc_id: str
    file_name: str | None
    mime_type: str
    char_count: int | None  # None: no text extracted yet
    strategy: str | None


def render_orchestrator_user_prompt(
    bundle: ConversationBundle, documents: Sequence[DocumentSummary]
) -> str:
    lines = [
        f"Conversation {bundle.conversation_id} (channel: {bundle.channel})",
        f"Subject: {bundle.subject or '(none)'}",
        "",
        f"Messages ({len(bundle.messages)}):",
    ]
    for message in bundle.messages:
        body = message.body
        if len(body) > _MAX_BODY_CHARS_IN_OVERVIEW:
            body = body[:_MAX_BODY_CHARS_IN_OVERVIEW] + " […truncated]"
        lines += [f"--- from {message.sender} at {message.received_at.isoformat()} ---", body]

    lines += ["", f"Documents ({len(documents)}):"]
    if not documents:
        lines.append("(none — extract from the message bodies alone)")
    for doc in documents:
        text_state = (
            "no text extracted yet"
            if doc.char_count is None
            else f"{doc.char_count} chars already extracted via {doc.strategy}"
        )
        lines.append(
            f"- doc_id={doc.doc_id} file={doc.file_name or '(unnamed)'} "
            f"type={doc.mime_type} — {text_state}"
        )
    return "\n".join(lines)
