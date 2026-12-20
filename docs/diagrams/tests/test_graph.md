# `tests/test_graph.py`

Checks the whole workflow.

Source: [tests/test_graph.py](../../../tests/test_graph.py)

```mermaid
flowchart LR
    T["tests"] --> R["run_thread() and process_for_sync()"]
    F["FakeModel"] --> R
    R --> A["assert: routing, tool loop, parts,<br/>vision, drafts, failures"]
```
