# `dispute/__init__.py`

The package marker. It holds no logic; it lets the other files be imported as `dispute.*`.

Source: [dispute/__init__.py](../../../dispute/__init__.py)

```mermaid
flowchart LR
    I["dispute/__init__.py"] --> A["api.py"]
    I --> S["sync.py"]
    I --> G["agents/"]
    I --> R["tenant.py and other modules"]
```
