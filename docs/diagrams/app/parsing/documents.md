# `app/parsing/documents.py`

Parses every attachment of a thread into text.

Source: [app/parsing/documents.py](../../../../app/parsing/documents.py)

```mermaid
flowchart TD
    T["supervisor/tools.py"] --> R["read_documents()"]
    R --> D["drop identical files"]
    D --> L["wait for the parsing lock"]
    L --> P["pdf.read_pdf()<br/>one per file"]
    P --> I{"looks like an injection?"}
    I -->|yes| F["mark the gate"]
    I --> OUT["ParsedDocument list, warnings"]
    F --> OUT
```
