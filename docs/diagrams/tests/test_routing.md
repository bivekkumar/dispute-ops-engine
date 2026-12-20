# `tests/test_routing.py`

Checks every supervisor route.

Source: [tests/test_routing.py](../../../tests/test_routing.py)

```mermaid
flowchart TD
    T["test functions"] --> RUN["run()"]
    RUN --> PC["api.process_conversation()"]
    FP["FakeProvider"] --> PC
    FM["FakeMail"] --> PC
    PC --> A["assert: calls, status, records, draft"]
```
