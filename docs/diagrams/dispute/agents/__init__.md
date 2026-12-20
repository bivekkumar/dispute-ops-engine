# `dispute/agents/__init__.py`

The package marker for the three agents.

Source: [dispute/agents/__init__.py](../../../../dispute/agents/__init__.py)

```mermaid
flowchart LR
    I["agents/__init__.py"] --> S["supervisor.py<br/>decides"]
    S --> E["extraction.py<br/>finds records"]
    S --> R["reply.py<br/>drafts answers"]
```
