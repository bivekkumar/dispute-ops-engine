# `app/parsing/tesseract.py`

Reads a page picture with Tesseract.

Source: [app/parsing/tesseract.py](../../../../app/parsing/tesseract.py)

```mermaid
flowchart TD
    IN["run_tesseract(picture)"] --> Q{"tesseract installed?"}
    Q -->|no| E["empty, confidence 0"]
    Q -->|yes| R["tesseract stdin stdout tsv"]
    R -->|failed| E
    R --> P["parse_tsv()"]
    P --> OUT["text, average confidence"]
```
