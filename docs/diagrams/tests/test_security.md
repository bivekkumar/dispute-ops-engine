# `tests/test_security.py`

Checks the security gate.

Source: [tests/test_security.py](../../../tests/test_security.py)

```mermaid
flowchart LR
    T["tests"] --> G["Gate"]
    T --> R["run_thread() with FakeModel"]
    G --> A["assert: secrets removed, data masked"]
    R --> B["assert: nothing unmasked sent, no draft on injection"]
```
