# `app/extraction/graph.py`

Extraction as a graph. The steps are fixed.

Source: [app/extraction/graph.py](../../../../app/extraction/graph.py)

```mermaid
flowchart TD
    S(["START"]) --> R["read_documents"]
    R -->|split_into_parts: one Send per part| X["extract"]
    X --> C["check"]
    C -->|no UTR found, first time| V["read_again_with_vision"]
    C -->|otherwise| RU["apply_rules"]
    V -->|new text| X
    V -->|nothing new| RU
    RU --> E(["END"])
    B["build_extraction()<br/>run by supervisor/tools.py"] -.-> S
```
