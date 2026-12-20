# `dispute/tools.py`

The two tools the extraction agent can call.

Source: [dispute/tools.py](../../../dispute/tools.py)

```mermaid
flowchart TD
    AG["extraction agent"] --> REG["ToolRegistry.get()"]
    REG --> PA["ToolSpec.parse_arguments()"]
    PA --> RD["read_document_tool handler"]
    PA --> XR["extract_records_tool handler"]
    RD --> READ["_read()"]
    READ --> F["fetch() with retry_transient()"]
    F --> OO["ocr_once()"]
    OO --> OCR["ocr.extract_text()"]
    OCR --> SD["RunState.store_document()"]
    SD --> PV["DocumentText.preview()"]
    PV --> AG
    XR --> ONE["extract_one()"]
    ONE --> EC["extract.extract_conversation()"]
    EC --> REC["RunState.records"]
    REC --> SUM["summarize()<br/>counts only, no values"]
    SUM --> AG
```
