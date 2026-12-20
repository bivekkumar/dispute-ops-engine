# `app/extraction/state.py`

What travels through the extraction graph.

Source: [app/extraction/state.py](../../../../app/extraction/state.py)

```mermaid
flowchart LR
    IN["given: email, gate"] --> S["ExtractionState"]
    S --> F["files"]
    S --> X["texts<br/>merged: newer replaces older"]
    S --> R["records<br/>add_or_clear()"]
    S --> C["retried, improved<br/>the vision fallback"]
    S --> O["ExtractionResult<br/>kept, dropped, warnings"]
```
