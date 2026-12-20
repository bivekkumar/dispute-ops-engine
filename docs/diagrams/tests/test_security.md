# `tests/test_security.py`

Checks the security gate.

Source: [tests/test_security.py](../../../tests/test_security.py)

```mermaid
flowchart LR
    T["test functions"] --> G["gate()"]
    G --> SP["SecureProvider"]
    T --> PC["api.process_conversation()"]
    FP["FakeProvider"] --> PC
    SP --> A["assert: removed, masked, restored, flagged"]
    PC --> A
```
