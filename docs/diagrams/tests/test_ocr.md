# `tests/test_ocr.py`

Checks the order: Tesseract first, then vision.

Source: [tests/test_ocr.py](../../../tests/test_ocr.py)

```mermaid
flowchart LR
    T["tests"] --> R["read_pdf()"]
    F["pretend Tesseract + FakeModel"] --> R
    R --> A["assert: when vision is called"]
    T --> P["parse_tsv() and run_tesseract()"]
```
