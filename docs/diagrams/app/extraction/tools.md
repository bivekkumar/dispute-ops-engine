# `app/extraction/tools.py`

The tool the extraction agent can call.

Source: [app/extraction/tools.py](../../../../app/extraction/tools.py)

```mermaid
flowchart LR
    M["model asks: read_with_vision(n)"] --> T["ToolNode"]
    T --> F["read_with_vision()"]
    F --> P["pdf.read_pdf(force_vision=True)"]
    P --> C["Command<br/>texts, reread, ToolMessage"]
    C --> A["back to agent"]
```
