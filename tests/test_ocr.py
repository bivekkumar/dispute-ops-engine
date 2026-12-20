"""The order of reading a scanned page: Tesseract first, then the vision model."""

from __future__ import annotations

import asyncio
import shutil

from conftest import FakeModel, pdf

from app.parsing import pdf as pdf_reader
from app.parsing import tesseract
from app.shared.security import Gate


def read(settings, **kwargs):
    """Read a one-page scanned PDF."""
    return asyncio.run(pdf_reader.read_pdf(pdf(""), Gate(), settings, **kwargs))


def tesseract_says(monkeypatch, text, confidence):
    """Pretend Tesseract read this."""
    monkeypatch.setattr(pdf_reader, "run_tesseract", lambda _picture: (text, confidence))


def test_confident_tesseract_needs_no_vision(settings, use_model, monkeypatch):
    """A good reading is kept, and nothing is sent to the model."""
    model = use_model(FakeModel())
    tesseract_says(monkeypatch, "UTR 111111111111 clear print", 92.0)

    assert read(settings) == ("UTR 111111111111 clear print", 0)
    assert model.calls == []


def test_low_confidence_falls_back_to_vision(settings, use_model, monkeypatch):
    """A doubtful reading is thrown away."""
    model = use_model(FakeModel(transcript="vision text"))
    tesseract_says(monkeypatch, "U7R 1l1l1l blurry", 41.0)

    assert read(settings) == ("vision text", 0)
    assert model.calls == ["vision"]


def test_forced_vision_skips_tesseract(settings, use_model, monkeypatch):
    """The second pass goes straight to the model."""
    model = use_model(FakeModel(transcript="vision text"))
    tesseract_says(monkeypatch, "very confident but wrong", 99.0)

    assert read(settings, force_vision=True) == ("vision text", 0)
    assert model.calls == ["vision"]


def test_tsv_is_turned_into_lines_and_a_score():
    """Words are joined by line; rows that are not words are ignored."""
    header = "level\tpage\tblock\tpar\tline\tword\tleft\ttop\twidth\theight\tconf\ttext"
    rows = [
        "4\t1\t1\t1\t1\t0\t0\t0\t9\t9\t-1\t",
        "5\t1\t1\t1\t1\t1\t0\t0\t9\t9\t90\tPlease",
        "5\t1\t1\t1\t1\t2\t0\t0\t9\t9\t80\thold",
        "5\t1\t1\t1\t2\t1\t0\t0\t9\t9\t70\tfunds",
    ]

    assert tesseract.parse_tsv("\n".join([header, *rows])) == ("Please hold\nfunds", 80.0)


def test_missing_tesseract_is_not_an_error(monkeypatch):
    """Without the program the reading is empty, so vision takes over."""
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    assert tesseract.run_tesseract(b"picture") == ("", 0.0)
