# `app/parsing/__init__.py`

Document parsing, which turns attached files into text.

Source: [app/parsing/__init__.py](../../../../app/parsing/__init__.py)

```mermaid
flowchart LR
    I["__init__.py"] --> D["documents.py"]
    D --> P["pdf.py"]
    P --> T["tesseract.py"]
    P --> Q["prompts.py"]
```
