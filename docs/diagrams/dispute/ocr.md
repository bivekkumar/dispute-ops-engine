# `dispute/ocr.py`

Gets text out of PDFs.

Source: [dispute/ocr.py](../../../dispute/ocr.py)

```mermaid
flowchart TD
    T["tools.read_document"] --> BC["build_ocr_chain() / build_strategy()"]
    BC --> EX["extract_text()"]
    EX --> Q{"text pages AND scanned pages?"}
    Q -->|yes| PR["_profile_pages()"]
    PR --> MIX["_read_mixed()"]
    Q -->|no| NAT["NativePdfStrategy.try_extract()"]
    NAT -->|no text| RW["read_window()"]
    MIX --> READ["read_pages()"]
    RW --> READ
    READ --> TES["TesseractStrategy<br/>_run_tesseract()"]
    READ --> VIS["VisionLlmStrategy<br/>_transcribe_all()"]
    TES --> RAS["rasterize_pdf()"]
    VIS --> RAS
    VIS --> LLM["llm.structured() with page image"]
    LLM -->|failed twice| WHY["_failure_reason()<br/>page marked failed"]
    NAT -->|text found| RES["OcrResult"]
    MIX --> RES
    RW --> RES
    W["PageWindow, window_for()<br/>page limits"] -.-> EX
```
