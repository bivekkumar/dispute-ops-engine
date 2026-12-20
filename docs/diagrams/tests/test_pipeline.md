# `tests/test_pipeline.py`

Checks the whole flow: the supervisor's choices, extraction, drafts.

Source: [tests/test_pipeline.py](../../../tests/test_pipeline.py)

```mermaid
flowchart LR
    T["tests"] --> R["run_thread(), run_threads()<br/>and process_for_sync()"]
    F["FakeModel"] --> R
    R --> A["assert: routing, parts, vision fallback,<br/>drafts, failures, overlap"]
```
