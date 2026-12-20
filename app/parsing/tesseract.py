"""Read a page picture with Tesseract, a free OCR program that runs on this computer.

Install the program separately (see the README). Without it every scanned page
goes to the vision model instead.
"""

from __future__ import annotations

import logging
import shutil
import subprocess

log = logging.getLogger("app.parsing")

TIMEOUT_SECONDS = 60


def run_tesseract(picture: bytes) -> tuple[str, float]:
    """Return the text of a PNG picture and how sure Tesseract is (0 to 100).

    Returns ``("", 0)`` if Tesseract is not installed or fails.
    """
    program = shutil.which("tesseract")
    if program is None:
        log.warning("tesseract is not installed; using the vision model")
        return "", 0.0
    try:
        # "stdin stdout" sends the picture through memory, never to a file.
        # "tsv" gives one row per word, with a confidence for each.
        done = subprocess.run(
            [program, "stdin", "stdout", "tsv"],
            input=picture,
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
            check=True,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        log.warning("tesseract failed: %s", type(exc).__name__)
        return "", 0.0
    return parse_tsv(done.stdout.decode("utf-8", errors="replace"))


def parse_tsv(tsv: str) -> tuple[str, float]:
    """Rebuild the lines from Tesseract's table and average the word confidences."""
    lines: dict[tuple[str, ...], list[str]] = {}
    scores: list[float] = []
    for row in tsv.splitlines()[1:]:  # the first row is the column names
        cells = row.split("\t")
        # Level 5 rows are words; the others describe blocks and lines.
        if len(cells) < 12 or cells[0] != "5" or not cells[11].strip():
            continue
        lines.setdefault(tuple(cells[1:5]), []).append(cells[11])
        scores.append(float(cells[10]))
    text = "\n".join(" ".join(words) for words in lines.values())
    return text, sum(scores) / len(scores) if scores else 0.0
