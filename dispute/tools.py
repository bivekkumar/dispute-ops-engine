"""The tools the extraction agent can use:

- read_document: get the text of an attachment (with OCR if it is a scan).
- extract_dispute_records: turn the text into records.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import openai
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from dispute.extract import (
    ChunkSettings,
    ExtractionError,
    ExtractionResult,
    LabelledText,
    extract_conversation,
    extract_records,
)
from dispute.llm import ChatProvider, ModelSpec
from dispute.models import CRITICAL_FIELDS, ConversationBundle, ExtractionSchema
from dispute.ocr import (
    ALL_PAGES,
    OcrError,
    OcrResult,
    PageReader,
    PageWindow,
    TesseractNotAvailableError,
    build_ocr_chain,
    build_strategy,
    extract_text,
    pdf_page_count,
    read_window,
    window_for,
)

log = logging.getLogger("dispute.tools")

TRANSIENT_RETRY_ATTEMPTS = 3


class ToolError(Exception):
    """Base class for errors raised by tools."""


class ToolInputError(ToolError):
    """The model gave bad arguments. It is told, so it can correct itself."""


class ToolTransientError(ToolError):
    """A temporary failure that may work if tried again."""


class ToolFatalError(ToolError):
    """A serious failure that stops the run."""


async def retry_transient[T](fn: Callable[[], Awaitable[T]]) -> T:
    """Run a function, retrying up to 3 times on temporary failures."""
    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(TRANSIENT_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=0.2, max=2),
        retry=retry_if_exception_type(ToolTransientError),
        reraise=True,
    ):
        with attempt:
            return await fn()
    raise AssertionError("unreachable")  # pragma: no cover


@dataclass(frozen=True)
class ToolSpec:
    """Definition of one tool: name, description, inputs and the code behind it."""
    name: str
    description: str
    params: type[BaseModel]
    handler: Callable[..., Awaitable[dict[str, Any]]]

    def to_openai_tool(self) -> dict[str, Any]:
        """Describe the tool in the format the model API expects."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.params.model_json_schema(),
            },
        }

    def parse_arguments(self, raw: str) -> BaseModel:
        """Check the arguments the model supplied."""
        try:
            payload = json.loads(raw or "{}")
        except json.JSONDecodeError as exc:
            raise ToolInputError(f"arguments were not valid JSON: {exc}") from exc
        try:
            return self.params.model_validate(payload)
        except ValidationError as exc:
            raise ToolInputError(f"arguments did not match the tool's schema: {exc}") from exc


class ToolRegistry:
    """The set of tools available in one run."""
    def __init__(self, specs: list[ToolSpec]) -> None:
        """Store the tools by name."""
        self._specs = {spec.name: spec for spec in specs}

    def get(self, name: str) -> ToolSpec:
        """Find a tool by name."""
        try:
            return self._specs[name]
        except KeyError:
            raise ToolInputError(
                f"unknown tool {name!r} — available: {', '.join(sorted(self._specs))}"
            ) from None

    def to_openai_tools(self, *, exclude: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
        """Describe all allowed tools for the model."""
        return [spec.to_openai_tool() for name, spec in self._specs.items() if name not in exclude]

    def names(self) -> tuple[str, ...]:
        """The names of all tools."""
        return tuple(self._specs)


PREVIEW_CHARS = 2000


def page_ranges(pages: Sequence[int]) -> str:
    """Show page numbers compactly, such as "1-3, 7-8"."""
    out: list[str] = []
    for page in sorted(set(pages)):
        if out and int(out[-1].rsplit("-", 1)[-1]) == page - 1:
            out[-1] = f"{out[-1].split('-')[0]}-{page}"
        else:
            out.append(str(page))
    return ", ".join(out)


@dataclass
class DocumentText:
    """The text read from one document."""
    doc_id: str
    file_name: str | None
    mime_type: str
    text: str
    strategy_used: str
    page_count: int | None = None
    truncated: bool = False
    #: 1-based pages this text covers; ``None`` when unknown (stored text, not a PDF).
    pages_read: tuple[int, ...] | None = None
    #: Pages sent to a page reader that gave no usable answer; they
    #: are also among the pages left out.
    pages_failed: tuple[int, ...] = ()

    @property
    def pages_left_out(self) -> int:
        """How many pages have not been read."""
        if self.page_count is None or self.pages_read is None:
            return 0
        return self.page_count - len(set(self.pages_read))

    def preview(self, limit: int = PREVIEW_CHARS) -> dict[str, Any]:
        """A short summary shown to the model, instead of the whole document."""
        body = self.text[:limit]
        return {
            "doc_id": self.doc_id,
            "file_name": self.file_name,
            "mime_type": self.mime_type,
            "strategy_used": self.strategy_used,
            "page_count": self.page_count,
            "char_count": len(self.text),
            "truncated": self.truncated or len(self.text) > limit,
            "pages_read": page_ranges(self.pages_read) if self.pages_read is not None else None,
            "pages_left_out": self.pages_left_out,
            "pages_not_transcribed": page_ranges(self.pages_failed) if self.pages_failed else None,
            "text_preview": body,
        }


@dataclass
class RunState:
    """The working memory of one run: texts read, records found and counters."""

    documents: dict[str, DocumentText] = field(default_factory=dict)
    #: Every read kept per document, so reading pages 41-80 adds to pages
    #: 1-40 instead of replacing them. ``documents`` is the merge.
    document_parts: dict[str, list[DocumentText]] = field(default_factory=dict)
    records: list[dict[str, Any]] = field(default_factory=list)

    extraction_ran: bool = False
    extraction_attempts: int = 0
    model_id: str | None = None
    model_provider: str | None = None
    used_repair: bool = False

    tool_calls_made: int = 0
    calls_per_tool: dict[str, int] = field(default_factory=dict)
    cost_usd: float = 0.0

    #: Why this bundle looked hard, as the tools discovered it — an OCR
    #: fallback, a failed read, an oversized document. Drives the
    #: escalation to the agent loop.
    difficulties: set[str] = field(default_factory=set)

    def note_tool_call(self, name: str) -> None:
        """Count a tool call."""
        self.tool_calls_made += 1
        self.calls_per_tool[name] = self.calls_per_tool.get(name, 0) + 1

    def add_cost(self, amount: float | None) -> None:
        """Add to the running cost."""
        if amount:
            self.cost_usd += amount

    def text_for(self, doc_ids: list[str]) -> list[DocumentText]:
        """Return the texts of the chosen documents."""
        return [self.documents[d] for d in doc_ids if d in self.documents]

    def store_document(self, text: DocumentText) -> DocumentText:
        """Save a read of a document, merging it with pages read earlier."""
        parts = self.document_parts.setdefault(text.doc_id, [])
        if text.pages_read is None:
            parts.clear()
        else:
            new = set(text.pages_read)
            parts[:] = [p for p in parts if p.pages_read is not None and not set(p.pages_read) <= new]
        parts.append(text)
        parts.sort(key=lambda p: min(p.pages_read, default=0) if p.pages_read else 0)
        if len(parts) == 1:
            merged = text
        else:
            pages = tuple(sorted({n for p in parts for n in p.pages_read or ()}))
            # A page that failed once but was read by a later read is not failed.
            failed = tuple(sorted({n for p in parts for n in p.pages_failed} - set(pages)))
            strategies = list(dict.fromkeys(p.strategy_used for p in parts))
            merged = DocumentText(
                doc_id=text.doc_id,
                file_name=text.file_name,
                mime_type=text.mime_type,
                text="\n\n".join(p.text for p in parts),
                strategy_used="+".join(strategies),
                page_count=text.page_count,
                truncated=text.page_count is not None and len(pages) < text.page_count,
                pages_read=pages,
                pages_failed=failed,
            )
        self.documents[text.doc_id] = merged
        return merged


READ_DOCUMENT = "read_document"

#: A document above either threshold marks the bundle as difficult, which is
#: what escalates it to the agent loop.
LARGE_DOCUMENT_CHARS = 60_000


# Inputs of the read_document tool.
class ReadDocumentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_id: str = Field(description="The document's doc_id, as listed in the conversation.")
    strategy: Literal["auto", "native_pdf", "tesseract", "vision_llm"] = Field(
        default="auto",
        description="'auto' uses the text already extracted, or the tenant's normal OCR "
        "chain. Name a strategy only to re-read a document whose text looked unusable.",
    )
    first_page: int | None = Field(default=None, ge=1, description="1-based, inclusive.")
    last_page: int | None = Field(default=None, ge=1, description="1-based, inclusive.")


@dataclass(frozen=True)
class ConversationDocument:
    """A document the agent may read."""

    doc_id: str
    file_name: str | None
    mime_type: str
    extracted_text: str | None
    strategy: str | None
    load_bytes: Callable[[], Awaitable[bytes]] | None = None


@dataclass(frozen=True)
class OcrSettings:
    """How scanned pages should be read."""
    chain: Sequence[str]
    vision_model: ModelSpec | None
    provider: ChatProvider
    #: Cap on pages rendered as images per read (tesseract, vision_llm);
    #: ``None`` = no cap. Native PDF text is never capped.
    image_max_pages: int | None


def _window(args: ReadDocumentArgs) -> PageWindow:
    """Turn first_page and last_page into a page range."""
    try:
        return PageWindow(first=args.first_page or 1, last=args.last_page)
    except ValueError as exc:
        raise ToolInputError(str(exc)) from exc


def read_document_tool(documents: Mapping[str, ConversationDocument], ocr: OcrSettings) -> ToolSpec:
    """Build the read_document tool."""
    async def handler(args: ReadDocumentArgs, state: RunState) -> dict[str, Any]:
        """Run when the model asks to read a document."""
        doc = documents.get(args.doc_id)
        if doc is None:
            raise ToolInputError(
                f"unknown doc_id {args.doc_id!r} — available: {', '.join(documents) or 'none'}"
            )
        if args.strategy not in ("auto", *ocr.chain):
            raise ToolInputError(
                f"strategy {args.strategy!r} is not enabled for this tenant "
                f"(enabled: {', '.join(ocr.chain)})"
            )
        window = _window(args)
        whole_document = args.first_page is None and args.last_page is None

        if args.strategy == "auto" and whole_document and doc.extracted_text:
            text = DocumentText(
                doc_id=doc.doc_id,
                file_name=doc.file_name,
                mime_type=doc.mime_type,
                text=doc.extracted_text,
                strategy_used=doc.strategy or "stored",
            )
        else:
            text = await _read(doc, args.strategy, window, state)

        merged = state.store_document(text)
        if merged.truncated:
            # Never silent: the model sees pages_left_out and may read the
            # rest with first_page/last_page; the log says what was skipped.
            log.warning(
                "a document: read pages %s of %d (%d not transcribed; image page cap "
                "OCR_MAX_PAGES=%s)",
                page_ranges(merged.pages_read or ()),
                merged.page_count,
                len(merged.pages_failed),
                ocr.image_max_pages,
            )
        if len(merged.text) > LARGE_DOCUMENT_CHARS or merged.truncated:
            state.difficulties.add("large_document")
        return merged.preview()

    async def _read(
        doc: ConversationDocument, strategy: str, window: PageWindow, state: RunState
    ) -> DocumentText:
        """Download the file and read its text."""
        if doc.load_bytes is None:
            raise ToolInputError(
                f"document {doc.doc_id!r} has no stored file to re-read; only its "
                "existing text (strategy 'auto') is available"
            )
        load = doc.load_bytes

        async def fetch() -> bytes:
            """Get the file's bytes."""
            try:
                return await load()
            except Exception as exc:
                raise ToolTransientError(f"could not load {doc.doc_id!r}: {exc}") from exc

        data: bytes = await retry_transient(fetch)
        page_count = pdf_page_count(data)
        # A page-range read after an earlier read (the rest of a capped mixed
        # PDF) skips pages already read, so text pages are not repeated.
        already = (
            {n for part in state.document_parts.get(doc.doc_id, []) for n in part.pages_read or ()}
            if window != ALL_PAGES
            else set()
        )

        async def ocr_once() -> tuple[OcrResult, bool]:
            """Make one attempt at reading the text."""
            try:
                if strategy == "auto":
                    chain = build_ocr_chain(
                        ocr.chain, vision_model=ocr.vision_model, provider=ocr.provider
                    )
                    result = await extract_text(
                        chain,
                        data,
                        pages=window,
                        image_max_pages=ocr.image_max_pages,
                        skip_pages=already,
                    )
                    return result, result.is_scanned
                single = build_strategy(
                    strategy, vision_model=ocr.vision_model, provider=ocr.provider
                )
                used_window = window_for(single, window, ocr.image_max_pages)
                fell_back = strategy != ocr.chain[0]
                if isinstance(single, PageReader):
                    # Exact pages, so a page that could not be transcribed is reported.
                    read = await read_window(single, data, used_window)
                    if read is None:
                        raise OcrError(f"{strategy} extracted no text from {doc.doc_id!r}")
                    return read, fell_back
                extracted = await single.try_extract(data, pages=used_window)
                if not extracted or not extracted.strip():
                    raise OcrError(f"{strategy} extracted no text from {doc.doc_id!r}")
                return OcrResult(extracted, strategy, fell_back, used_window), fell_back
            except (OcrError, TesseractNotAvailableError, ValueError) as exc:
                state.difficulties.add("ocr_failed")
                raise ToolInputError(str(exc)) from exc
            except Exception as exc:
                raise ToolTransientError(f"OCR of {doc.doc_id!r} failed: {exc}") from exc

        result, fell_back = await retry_transient(ocr_once)
        text, used, used_window, exact_pages = (
            result.text,
            result.strategy,
            result.window,
            result.pages_read,
        )
        if fell_back:
            state.difficulties.add("ocr_fallback")
        if result.pages_failed:
            state.difficulties.add("ocr_partial")
        if page_count is None:
            pages = None
        elif exact_pages is not None:
            pages = exact_pages
        else:
            pages = tuple(i + 1 for i in used_window.indices(page_count))
        return DocumentText(
            doc_id=doc.doc_id,
            file_name=doc.file_name,
            mime_type=doc.mime_type,
            text=text,
            strategy_used=used,
            page_count=page_count,
            # Same as used_window.truncates(page_count) when pages is the window.
            truncated=page_count is not None
            and pages is not None
            and len(set(pages)) < page_count,
            pages_read=pages,
            pages_failed=result.pages_failed,
        )

    return ToolSpec(
        name=READ_DOCUMENT,
        description=(
            "Read one document's text. Returns a preview, the character count, which "
            "strategy produced it, which pages were read and how many were left out. "
            "Reading more pages of the same document adds to the text already read."
        ),
        params=ReadDocumentArgs,
        handler=handler,
    )


EXTRACT_RECORDS = "extract_dispute_records"

#: Gateway failures worth retrying. Anything else (a 400, an auth failure) is
#: permanent and retrying it only burns the budget.
_TRANSIENT_GATEWAY_ERRORS: tuple[type[Exception], ...] = (
    openai.APIConnectionError,
    openai.APITimeoutError,
    openai.RateLimitError,
    openai.InternalServerError,
)


# Inputs of the extraction tool.
class ExtractRecordsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_ids: list[str] = Field(
        default_factory=list,
        description="doc_ids of documents already read with read_document to include. "
        "Message bodies are always included.",
    )


def extract_records_tool(
    *,
    bundle: ConversationBundle,
    provider: ChatProvider,
    schema: ExtractionSchema,
    extract_model: ModelSpec,
    repair_model: ModelSpec | None,
    system_prompt: str,
    chunking: ChunkSettings | None = None,
) -> ToolSpec:
    """Build the extract_dispute_records tool."""
    async def handler(args: ExtractRecordsArgs, state: RunState) -> dict[str, Any]:
        """Run when the model asks to extract records."""
        unread = [d for d in args.document_ids if d not in state.documents]
        if unread:
            raise ToolInputError(
                f"read these documents with read_document first: {', '.join(unread)}"
            )
        texts = [
            LabelledText(label=doc.file_name or doc.doc_id, text=doc.text)
            for doc in state.text_for(args.document_ids)
        ]

        async def extract_one(user_content: str) -> ExtractionResult:
            """Send one extraction request, with retries."""

            async def call() -> ExtractionResult:
                """The request itself."""
                try:
                    return await extract_records(
                        provider,
                        schema=schema,
                        extract_model=extract_model,
                        repair_model=repair_model,
                        system_prompt=system_prompt,
                        user_content=user_content,
                    )
                except _TRANSIENT_GATEWAY_ERRORS as exc:
                    raise ToolTransientError(f"model gateway error: {exc}") from exc

            return await retry_transient(call)

        try:
            result = await extract_conversation(bundle, texts, extract_one, chunking=chunking)
        except ExtractionError as exc:
            raise ToolTransientError(str(exc)) from exc

        state.records = result.records
        state.extraction_ran = True
        state.extraction_attempts += 1
        state.model_id = result.model_id
        state.model_provider = result.model_provider
        state.used_repair = state.used_repair or result.used_repair
        state.add_cost(result.cost_usd)
        return summarize(result.records)

    return ToolSpec(
        name=EXTRACT_RECORDS,
        description=(
            "Extract dispute records from the message bodies plus the named documents. "
            "Returns how many records were found and which key fields each has."
        ),
        params=ExtractRecordsArgs,
        handler=handler,
    )


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Tell the model how many records were found, without showing their values."""
    return {
        "record_count": len(records),
        "records": [
            {"has": [name for name in CRITICAL_FIELDS if record.get(name) not in (None, "")]}
            for record in records
        ],
    }
