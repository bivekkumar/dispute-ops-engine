"""Get text out of a PDF. Pages that are pictures (scans) are read by a vision model."""

from __future__ import annotations

import base64

import openai
import pymupdf
from pydantic import BaseModel, ConfigDict

from app.config import Settings
from app.extraction.prompts import VISION_PROMPT
from app.shared.llm import ask
from app.shared.security import Gate

# A page with fewer characters than this is treated as a picture.
MIN_TEXT = 10
DPI = 200
VISION_MODEL = "gpt-4o"
# Vision costs money per page, so each document gets at most this many.
MAX_SCANNED_PAGES = 40


# The shape of the vision model's answer.
class Transcript(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str


async def read_pdf(
    data: bytes, gate: Gate, settings: Settings, *, force_vision: bool = False
) -> tuple[str, int]:
    """Return the text of a PDF and the number of pages that could NOT be read.

    ``force_vision`` reads every page as a picture, for text that came out garbled.
    """
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except pymupdf.FileDataError:
        return "", 1
    texts, unread, scans = [], 0, 0
    with document:
        if document.needs_pass:
            return "", 1  # password-protected
        for page in document:
            text = page.get_text().strip()
            if len(text) > MIN_TEXT and not force_vision:
                texts.append(text)
                continue
            if not (text or page.get_images() or page.get_drawings()):
                continue  # a truly blank page
            if scans >= MAX_SCANNED_PAGES:
                unread += 1
                continue
            scans += 1
            picture = base64.b64encode(page.get_pixmap(dpi=DPI).tobytes("png")).decode()
            try:
                answer = await ask(
                    gate,
                    settings,
                    VISION_MODEL,
                    Transcript,
                    VISION_PROMPT,
                    "Transcribe this page.",
                    image_url=f"data:image/png;base64,{picture}",
                )
                texts.append(answer.text)
            except (ValueError, openai.LengthFinishReasonError):
                unread += 1  # never treat a failed page as blank
    return "\n\n".join(texts), unread
