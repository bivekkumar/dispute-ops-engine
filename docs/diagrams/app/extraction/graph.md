# `app/extraction/graph.py`

The extraction agent as a graph.

Source: [app/extraction/graph.py](../../../../app/extraction/graph.py)

```mermaid
flowchart TD
    S(["START"]) --> R["read_documents"]
    R -->|split_into_parts: one Send per part| X["extract"]
    X --> C["check"]
    C -->|no UTR found, first time| A["agent"]
    C -->|otherwise| RU["apply_rules"]
    A -->|wants a tool| T["tools: read_with_vision"]
    T --> A
    A -->|got better text| X
    A -->|nothing new| RU
    RU --> E(["END"])
    B["build_extraction()<br/>run by supervisor/tools.py"] -.-> S
```
