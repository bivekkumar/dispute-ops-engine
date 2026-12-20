# `app/parsing/pdf.py`

Text out of PDFs: text layer, then Tesseract, then vision.

Source: [app/parsing/pdf.py](../../../../app/parsing/pdf.py)

```mermaid
flowchart TD
    IN["read_pdf()"] --> O{"opens, no password?"}
    O -->|no| U["count as unread"]
    O -->|yes| P["for each page"]
    P --> T{"has a text layer?"}
    T -->|yes| K["keep the text"]
    T -->|no| B{"blank?"}
    B -->|yes| SK["skip"]
    B -->|no| L{"under MAX_SCANNED_PAGES?"}
    L -->|no| U
    L -->|yes| TS["tesseract.run_tesseract()"]
    TS --> C{"confidence at least MIN_CONFIDENCE?"}
    C -->|yes| K
    C -->|no| V["llm.ask(Transcript) with page picture"]
    V -->|ok| K
    V -->|failed| U
    K --> OUT["text, unread pages"]
    U --> OUT
```
