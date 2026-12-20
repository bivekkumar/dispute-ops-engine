# `app/extraction/state.py`

What travels through the extraction graph.

Source: [app/extraction/state.py](../../../../app/extraction/state.py)

```mermaid
flowchart LR
    IN["given: email, gate, documents"] --> S["ExtractionState"]
    S --> R["records"]
    S --> O["ExtractionResult<br/>kept, dropped, found_utr"]
```
