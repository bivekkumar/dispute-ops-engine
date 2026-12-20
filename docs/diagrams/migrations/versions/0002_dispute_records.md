# `migrations/versions/0002_dispute_records.py`

The second database version.

Source: [migrations/versions/0002_dispute_records.py](../../../../migrations/versions/0002_dispute_records.py)

```mermaid
flowchart LR
    V1["version 0001"] --> UP["upgrade()"]
    UP --> T["_text() columns"]
    UP --> D["dispute_records table and indexes"]
    DOWN["downgrade()"] -.->|drops| D
```
