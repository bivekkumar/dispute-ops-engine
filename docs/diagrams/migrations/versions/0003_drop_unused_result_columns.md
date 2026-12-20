# `migrations/versions/0003_drop_unused_result_columns.py`

The third database version.

Source: [migrations/versions/0003_drop_unused_result_columns.py](../../../../migrations/versions/0003_drop_unused_result_columns.py)

```mermaid
flowchart LR
    UP["upgrade()"] -->|drops| C["extraction_results:<br/>orchestrator_status, model_id, cost_usd"]
    DOWN["downgrade()"] -.->|adds back, empty| C
```
