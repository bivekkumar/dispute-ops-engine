# `app/extraction/pdf.py`

Text out of PDFs, with vision for scans.

Source: [app/extraction/pdf.py](../../../../app/extraction/pdf.py)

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
    L -->|yes| V["llm.ask(Transcript) with page picture"]
    V -->|ok| K
    V -->|failed| U
    K --> OUT["text, unread pages"]
    U --> OUT
```
