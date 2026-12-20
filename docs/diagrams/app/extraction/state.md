# `app/extraction/state.py`

The extraction agent's notebook.

Source: [app/extraction/state.py](../../../../app/extraction/state.py)

```mermaid
flowchart LR
    T["ThreadState"] --> E["ExtractionState"]
    E --> F["files"]
    E --> X["texts<br/>merged: newer replaces older"]
    E --> R["records<br/>add_or_clear()"]
    E --> M["messages<br/>add_messages"]
    E --> C["turns, reread"]
```
