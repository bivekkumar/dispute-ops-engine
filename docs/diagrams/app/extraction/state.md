# `app/extraction/state.py`

The extraction agent's notebook.

Source: [app/extraction/state.py](../../../../app/extraction/state.py)

```mermaid
flowchart LR
    IN["given: email, gate"] --> S["ExtractionState"]
    S --> F["files"]
    S --> X["texts<br/>merged: newer replaces older"]
    S --> R["records<br/>add_or_clear()"]
    S --> M["messages<br/>add_messages"]
    S --> C["turns, reread"]
    S --> O["ExtractionResult<br/>kept, dropped, warnings"]
```
