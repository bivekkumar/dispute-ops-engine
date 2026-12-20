# `tests/conftest.py`

Shared fake objects for the tests.

Source: [tests/conftest.py](../../../tests/conftest.py)

```mermaid
flowchart TD
    R["record()"] --> FP["FakeProvider"]
    P["pdf()"] --> C["conversation()"]
    S["settings fixture"] --> T["tests"]
    UP["use_provider fixture"] --> API["api._provider replaced"]
    FP --> UP
    C --> T
    API --> T
```
