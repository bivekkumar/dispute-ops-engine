# `tests/conftest.py`

Shared fakes for the tests.

Source: [tests/conftest.py](../../../tests/conftest.py)

```mermaid
flowchart LR
    R["record(), pdf(), conversation()"] --> T["tests"]
    F["FakeModel"] --> U["use_model<br/>replaces llm.chat_model"]
    S["settings"] --> T
    U --> T
```
