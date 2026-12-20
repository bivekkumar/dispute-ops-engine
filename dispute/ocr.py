"""The OCR strategy chain: run the tenant's ``ocr_chain`` strategies in order,
stopping at the first one that produces enough text. Omitting a strategy —
``vision_llm`` on an air-gapped install, say — is a config change, not a code
change.

Native text of 10 characters or fewer is treated the same as no text at all:
the document is scanned, fall through to the next strategy. That threshold
cannot tell three characters of garbage from four thousand characters of
ligature-mangled nonsense, which is exactly the judgement the orchestrator's
``read_document`` tool exists to make instead.

Every strategy honours a :class:`PageWindow`. Native text has no page cap: it
is cheap, and a 229-page NCRP export must be read to its last row.
Strategies that render page images (``tesseract``, ``vision_llm``) are capped
by ``image_max_pages`` (``OCR_MAX_PAGES``, default 40; 0 = no cap), because a
200-page scanned annexure would otherwise rasterize and transcribe every page
— unbounded time, and for ``vision_llm`` unbounded spend. The window actually
used is returned, so a capped read is reported, never silent.

Mixed PDFs: when the chain starts with ``native_pdf`` and has a page
reader after it, the decision is made per page. A page with no text layer
(10 characters or fewer) that carries an image is a scanned page; only those
pages go to the page reader, at most ``image_max_pages`` of them per read, and
the text is merged in page order. Pages with neither text nor an image are
blank and are not sent. A PDF whose pages are all text, or that has no text at
all, takes exactly the path it took before.

A page the vision model cannot transcribe (a refusal, an empty or unparsable
answer, a cut-off answer) is tried once more; if it fails again it is logged
(page number and reason only) and reported in ``pages_failed``, never passed
off as a blank page that was read.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import shutil
import subprocess
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import ClassVar, Protocol, runtime_checkable

import pymupdf
from pydantic import BaseModel, ConfigDict, ValidationError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from dispute.llm import (
    ChatProvider,
    ImagePart,
    ModelSpec,
    OutputTruncatedError,
    StructuredOutputError,
)

log = logging.getLogger(__name__)

MIN_NATIVE_TEXT_LENGTH = 10
#: Default cap on pages rendered as images per read (tesseract, vision_llm).
DEFAULT_MAX_PAGES = 40


class OcrError(Exception):
    """Every strategy in the configured chain failed to produce usable
    text. Carries the chain that was tried, for the trace and the support
    bundle."""


@dataclass(frozen=True)
class PageWindow:
    """Which pages to read: 1-based, inclusive, and never more than
    ``max_pages`` of them however wide the range (``None``: no cap)."""

    first: int = 1
    last: int | None = None
    max_pages: int | None = None

    def __post_init__(self) -> None:
        if self.first < 1:
            raise ValueError(f"first page must be >= 1, got {self.first}")
        if self.last is not None and self.last < self.first:
            raise ValueError(f"last page {self.last} is before first page {self.first}")
        if self.max_pages is not None and self.max_pages < 1:
            raise ValueError(f"max_pages must be >= 1, got {self.max_pages}")

    def indices(self, page_count: int) -> range:
        """0-based page indices to read from a document of ``page_count`` pages."""
        start = self.first - 1
        stop = min(page_count, self.last or page_count)
        if self.max_pages is not None:
            stop = min(stop, start + self.max_pages)
        return range(start, max(start, stop))

    def capped(self, limit: int | None) -> PageWindow:
        """This window with at most ``limit`` pages (``None``: unchanged)."""
        if limit is None or (self.max_pages is not None and self.max_pages <= limit):
            return self
        return replace(self, max_pages=limit)

    def truncates(self, page_count: int) -> bool:
        """True when this window leaves out pages the document has."""
        return len(self.indices(page_count)) < page_count


ALL_PAGES = PageWindow()


@dataclass(frozen=True)
class OcrResult:
    text: str
    strategy: str  # which named strategy produced it
    is_scanned: bool  # False only when the *first* strategy in the chain succeeded
    window: PageWindow = ALL_PAGES  # the window that strategy actually read
    #: 1-based pages this text covers, when that is not simply ``window``
    #: (a mixed PDF whose scanned pages were capped or already read, or pages
    #: that could not be transcribed).
    pages_read: tuple[int, ...] | None = None
    #: 1-based pages sent to a page reader that gave no usable answer.
    pages_failed: tuple[int, ...] = ()


@runtime_checkable
class OcrStrategy(Protocol):
    name: ClassVar[str]
    #: True for strategies that render page images (slow, or paid per page);
    #: only those are held to ``image_max_pages``.
    renders_pages: ClassVar[bool]

    async def try_extract(self, data: bytes, *, pages: PageWindow = ALL_PAGES) -> str | None:
        """Return extracted text, or ``None``/empty if this strategy could
        not extract anything from ``data`` — never raise for "no text
        found"; raise only for a genuine operational failure (a
        misconfigured strategy, an unreachable API)."""
        ...


@runtime_checkable
class PageReader(Protocol):
    """A page-image strategy that can read chosen pages, one text per page."""

    name: ClassVar[str]

    async def read_pages(self, data: bytes, page_numbers: Sequence[int]) -> dict[int, str] | None:
        """Text per 1-based page ("" when a page has no text), or ``None`` if
        ``data`` is not a readable PDF. A page that could not be transcribed
        is left out of the dict. Raises like ``try_extract``."""
        ...


@dataclass(frozen=True)
class _Page:
    number: int  # 1-based
    text: str
    scanned: bool  # no text layer, but an image on the page


def _profile_pages(data: bytes, pages: PageWindow) -> list[_Page] | None:
    """Native text per page in ``pages`` (pypdf, as ``NativePdfStrategy``
    reads it) and, for pages without text, whether they carry an image
    (pymupdf). ``None`` when pypdf cannot read the PDF."""
    try:
        reader = PdfReader(io.BytesIO(data))
        indices = pages.indices(len(reader.pages))
        texts = [reader.pages[i].extract_text() or "" for i in indices]
    except PdfReadError:
        return None
    empty = [i for i, t in zip(indices, texts, strict=True) if len(t.strip()) <= MIN_NATIVE_TEXT_LENGTH]
    with_image: set[int] | None = set()
    if empty:
        try:
            with pymupdf.open(stream=data, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
                with_image = {i for i in empty if doc[i].get_images()}
        except Exception:
            with_image = None  # cannot tell: treat every empty page as scanned
    return [
        _Page(
            number=i + 1,
            text=t,
            scanned=len(t.strip()) <= MIN_NATIVE_TEXT_LENGTH
            and (with_image is None or i in with_image),
        )
        for i, t in zip(indices, texts, strict=True)
    ]


def pdf_page_count(data: bytes) -> int | None:
    """Page count, or ``None`` when ``data`` isn't a readable PDF."""
    try:
        return len(PdfReader(io.BytesIO(data)).pages)
    except (PdfReadError, ValueError, OSError):
        return None


def _render_page_count(data: bytes) -> int | None:
    """Page count as the renderer (pymupdf) sees it, or ``None`` when it
    cannot open ``data`` (what ``rasterize_pdf`` would also return)."""
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
            return int(doc.page_count)
    except pymupdf.FileDataError:
        return None


async def read_window(reader: PageReader, data: bytes, window: PageWindow) -> OcrResult | None:
    """A whole-window read by a page reader, with exact pages: the same text
    ``try_extract`` returns (non-empty pages joined), but pages that could not
    be transcribed are reported in ``pages_failed`` and left out of
    ``pages_read`` instead of counting as read. ``pages_read`` is
    ``None`` when every page in the window was read, as before. ``None``
    when the file cannot be rendered or no page gave any text."""
    count = await asyncio.to_thread(_render_page_count, data)
    if count is None:
        return None
    numbers = [i + 1 for i in window.indices(count)]
    got = await reader.read_pages(data, numbers) if numbers else {}
    if got is None:
        return None
    ok = [n for n in numbers if n in got]
    failed = tuple(n for n in numbers if n not in got)
    text = "\n\n".join(got[n] for n in ok if got[n])
    if not text.strip():
        return None
    return OcrResult(
        text=text,
        strategy=reader.name,
        is_scanned=True,
        window=window,
        pages_read=tuple(ok) if failed else None,
        pages_failed=failed,
    )


def window_for(
    strategy: OcrStrategy, pages: PageWindow, image_max_pages: int | None
) -> PageWindow:
    """The window ``strategy`` reads: page-image strategies are capped,
    native text is not."""
    return pages.capped(image_max_pages) if strategy.renders_pages else pages


async def extract_text(
    strategies: list[OcrStrategy],
    data: bytes,
    *,
    pages: PageWindow = ALL_PAGES,
    image_max_pages: int | None = None,
    skip_pages: Collection[int] = (),
) -> OcrResult:
    """``skip_pages``: 1-based pages already read for this document; only a
    mixed PDF honours it, so a follow-up read of left-out scanned pages does
    not repeat the text pages (whole-document strategies read whole windows)."""
    if not strategies:
        raise OcrError("no OCR strategies configured (pipeline.ocr_chain is empty)")

    first = strategies[0]
    readers = [s for s in strategies[1:] if isinstance(s, PageReader)]
    if isinstance(first, NativePdfStrategy) and readers:
        profile = await asyncio.to_thread(_profile_pages, data, pages)
        if profile is not None:
            text = "\n".join(p.text for p in profile).strip()
            if len(text) > MIN_NATIVE_TEXT_LENGTH:
                if any(p.scanned for p in profile):
                    return await _read_mixed(
                        first, readers, data, profile, pages, image_max_pages, set(skip_pages)
                    )
                return OcrResult(text=text, strategy=first.name, is_scanned=False, window=pages)
            # No text layer anywhere: the whole-document fallback below, as before.

    window = window_for(first, pages, image_max_pages)
    text = await first.try_extract(data, pages=window)
    if text is not None and len(text.strip()) > MIN_NATIVE_TEXT_LENGTH:
        return OcrResult(text=text, strategy=first.name, is_scanned=False, window=window)

    for strategy in strategies[1:]:
        window = window_for(strategy, pages, image_max_pages)
        if isinstance(strategy, PageReader):
            result = await read_window(strategy, data, window)
            if result is not None:
                return result
            continue
        text = await strategy.try_extract(data, pages=window)
        if text is not None and text.strip():
            return OcrResult(text=text, strategy=strategy.name, is_scanned=True, window=window)

    tried = ", ".join(s.name for s in strategies)
    raise OcrError(f"every configured OCR strategy failed to extract text (tried: {tried})")


async def _read_mixed(
    first: OcrStrategy,
    readers: list[PageReader],
    data: bytes,
    profile: list[_Page],
    pages: PageWindow,
    image_max_pages: int | None,
    skip: set[int],
) -> OcrResult:
    """A PDF with text pages and scanned pages: text pages keep their
    native text, scanned pages are read by the first page reader that can
    open the file, at most ``image_max_pages`` of them; merged in page order.
    Scanned pages over the cap, and scanned pages that could not be
    transcribed (``pages_failed``), are left out of ``pages_read``
    (reported, and readable by a follow-up read of that page range)."""
    todo = [p for p in profile if p.number not in skip]
    if not todo:
        raise OcrError("every page in this range has already been read")
    scanned = [p.number for p in todo if p.scanned]
    chosen = scanned[:image_max_pages] if image_max_pages is not None else scanned
    left_out = set(scanned[len(chosen):])
    read: dict[int, str] = {}
    used = first.name
    if chosen:
        for reader in readers:
            try:
                got = await reader.read_pages(data, chosen)
            except TesseractNotAvailableError:
                continue  # misconfigured chain: keep the text pages, report the rest
            if got is not None:
                read, used = got, f"{first.name}+{reader.name}"
                break
        else:
            left_out |= set(chosen)  # no reader could open the file
    failed = tuple(n for n in chosen if n not in left_out and n not in read)
    covered = [p for p in todo if p.number not in left_out and p.number not in failed]
    text = "\n".join(read.get(p.number, "") if p.scanned else p.text for p in covered).strip()
    log.info(
        "mixed PDF: %d text pages, %d scanned pages read with %s, %d scanned pages left out, "
        "%d not transcribed (OCR_MAX_PAGES=%s)",
        sum(1 for p in covered if not p.scanned),
        sum(1 for n in chosen if n in read),
        used,
        len(left_out),
        len(failed),
        image_max_pages,
    )
    if not text:
        raise OcrError("no text in the pages read")
    return OcrResult(
        text=text,
        strategy=used,
        is_scanned=True,
        window=pages,
        pages_read=tuple(p.number for p in covered),
        pages_failed=failed,
    )


DEFAULT_RENDER_DPI = 200  # a good balance of legibility vs. payload/processing size


def rasterize_pdf(
    data: bytes,
    *,
    dpi: int = DEFAULT_RENDER_DPI,
    pages: PageWindow = ALL_PAGES,
    page_numbers: Sequence[int] | None = None,
) -> list[bytes] | None:
    """One PNG per page inside ``pages`` (or per 1-based page in
    ``page_numbers``, in that order), or ``None`` if ``data`` is not a
    readable PDF. Only those pages are rendered at all."""
    # pymupdf ships no type stubs (a C-extension binding with no official
    # ones published); the calls below are the only untyped surface in this
    # codebase's use of it.
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
            zoom = dpi / 72
            matrix = pymupdf.Matrix(zoom, zoom)  # type: ignore[no-untyped-call]
            indices = (
                [n - 1 for n in page_numbers]
                if page_numbers is not None
                else pages.indices(doc.page_count)
            )
            return [doc[i].get_pixmap(matrix=matrix).tobytes("png") for i in indices]
    except pymupdf.FileDataError:
        return None


class NativePdfStrategy:
    name: ClassVar[str] = "native_pdf"
    renders_pages: ClassVar[bool] = False

    async def try_extract(self, data: bytes, *, pages: PageWindow = ALL_PAGES) -> str | None:
        return await asyncio.to_thread(self._extract_sync, data, pages)

    @staticmethod
    def _extract_sync(data: bytes, pages: PageWindow) -> str | None:
        try:
            reader = PdfReader(io.BytesIO(data))
            texts = [reader.pages[i].extract_text() or "" for i in pages.indices(len(reader.pages))]
        except PdfReadError:
            return None
        text = "\n".join(texts).strip()
        return text or None


_TESSERACT_TIMEOUT_SECONDS = 60


class TesseractNotAvailableError(RuntimeError):
    """The configured binary was not found on ``PATH``. Raised rather than
    silently returning no text: an install that names ``tesseract`` in its
    ``ocr_chain`` but never installed the binary has a packaging bug, and
    should fail loudly at first use."""


class TesseractStrategy:
    name: ClassVar[str] = "tesseract"
    renders_pages: ClassVar[bool] = True

    def __init__(self, *, binary: str = "tesseract") -> None:
        self._binary = binary

    async def try_extract(self, data: bytes, *, pages: PageWindow = ALL_PAGES) -> str | None:
        resolved = shutil.which(self._binary)
        if resolved is None:
            raise TesseractNotAvailableError(
                f"{self._binary!r} was not found on PATH — install tesseract-ocr, or "
                f"remove 'tesseract' from pipeline.ocr_chain"
            )
        images = await asyncio.to_thread(rasterize_pdf, data, pages=pages)
        if images is None:
            return None

        texts = []
        for image in images:
            text = await asyncio.to_thread(_run_tesseract, resolved, image)
            if text:
                texts.append(text)
        return "\n\n".join(texts) or None

    async def read_pages(self, data: bytes, page_numbers: Sequence[int]) -> dict[int, str] | None:
        resolved = shutil.which(self._binary)
        if resolved is None:
            raise TesseractNotAvailableError(
                f"{self._binary!r} was not found on PATH — install tesseract-ocr, or "
                f"remove 'tesseract' from pipeline.ocr_chain"
            )
        images = await asyncio.to_thread(rasterize_pdf, data, page_numbers=page_numbers)
        if images is None:
            return None
        return {
            n: await asyncio.to_thread(_run_tesseract, resolved, image)
            for n, image in zip(page_numbers, images, strict=True)
        }


def _run_tesseract(binary: str, image_png: bytes) -> str:
    # `stdin`/`stdout` are tesseract's own special image/output names for
    # piping through a process rather than touching the filesystem.
    result = subprocess.run(
        [binary, "stdin", "stdout"],
        input=image_png,
        capture_output=True,
        timeout=_TESSERACT_TIMEOUT_SECONDS,
        check=False,
    )
    if result.returncode != 0:
        return ""
    return result.stdout.decode("utf-8", errors="replace").strip()


MAX_CONCURRENT_PAGES = 4
#: Tries per page when the answer is unusable (a refusal is often not repeated).
VISION_PAGE_ATTEMPTS = 2

_VISION_PROMPT = (
    "Transcribe all text visible in this document image exactly as it appears, "
    "including headers, tables, stamps, and handwritten annotations. Preserve "
    "line breaks where they aid readability. Do not summarize or omit any text."
)


class _TranscribedText(BaseModel):
    # OpenAI strict mode (llm.py sends "strict": True) rejects an object schema
    # without "additionalProperties": false with a 400, which failed every
    # scanned page.
    model_config = ConfigDict(extra="forbid")

    text: str


class VisionLlmStrategy:
    name: ClassVar[str] = "vision_llm"
    renders_pages: ClassVar[bool] = True

    def __init__(
        self,
        *,
        provider: ChatProvider,
        model: ModelSpec,
        max_concurrent_pages: int = MAX_CONCURRENT_PAGES,
    ) -> None:
        self._provider = provider
        self._model = model
        self._max_concurrent_pages = max_concurrent_pages

    async def try_extract(self, data: bytes, *, pages: PageWindow = ALL_PAGES) -> str | None:
        result = await read_window(self, data, pages)
        return result.text if result is not None else None

    async def read_pages(self, data: bytes, page_numbers: Sequence[int]) -> dict[int, str] | None:
        images = await asyncio.to_thread(rasterize_pdf, data, page_numbers=page_numbers)
        if images is None:
            return None
        texts = await self._transcribe_all(images, page_numbers)
        return {n: t for n, t in zip(page_numbers, texts, strict=True) if t is not None}

    async def _transcribe_all(
        self, images: list[bytes], page_numbers: Sequence[int]
    ) -> list[str | None]:
        """One text per image; ``None`` for a page that gave no usable
        answer twice. Gateway errors (a 400, a timeout) still raise."""
        semaphore = asyncio.Semaphore(self._max_concurrent_pages)

        async def transcribe(image: bytes, page: int) -> str | None:
            async with semaphore:
                for attempt in range(1, VISION_PAGE_ATTEMPTS + 1):
                    try:
                        result = await self._provider.structured(
                            model=self._model,
                            system_prompt=_VISION_PROMPT,
                            user_content="Transcribe this page.",
                            schema=_TranscribedText,
                            images=[ImagePart(mime_type="image/png", data=image)],
                        )
                    except StructuredOutputError as exc:
                        if attempt < VISION_PAGE_ATTEMPTS:
                            continue
                        # Page number and reason only: the raw answer can quote the page.
                        log.warning(
                            "vision could not transcribe page %d after %d tries: %s (%s)",
                            page,
                            attempt,
                            type(exc).__name__,
                            _failure_reason(exc),
                        )
                        return None
                    return str(result.data.get("text", ""))
                return None  # unreachable: VISION_PAGE_ATTEMPTS >= 1

        return list(
            await asyncio.gather(
                *(transcribe(image, page) for image, page in zip(images, page_numbers, strict=True))
            )
        )


def _failure_reason(exc: StructuredOutputError) -> str:
    """A fixed label for why a structured answer was unusable; never its text."""
    if isinstance(exc, OutputTruncatedError):
        return "cut off at the output limit"
    if isinstance(exc.__cause__, json.JSONDecodeError):
        return "not valid JSON"
    if isinstance(exc.__cause__, ValidationError):
        return "did not match the schema"
    if not exc.raw_text:
        return "empty answer or refusal"
    return "unusable answer"


# --- strategy factory ---


def build_strategy(
    name: str, *, vision_model: ModelSpec | None, provider: ChatProvider
) -> OcrStrategy:
    if name == "native_pdf":
        return NativePdfStrategy()
    if name == "tesseract":
        return TesseractStrategy()
    if name == "vision_llm":
        if vision_model is None:
            raise ValueError("vision_llm needs a vision model (VISION_MODEL)")
        return VisionLlmStrategy(provider=provider, model=vision_model)
    raise ValueError(f"unknown OCR strategy {name!r} (known: native_pdf, tesseract, vision_llm)")


def build_ocr_chain(
    chain: Sequence[str], *, vision_model: ModelSpec | None, provider: ChatProvider
) -> list[OcrStrategy]:
    """The tenant's chain, in order. Omitting a strategy — `vision_llm` on an
    install that must never send a document to an external model — is a config
    change, not a code change."""
    return [build_strategy(name, vision_model=vision_model, provider=provider) for name in chain]
