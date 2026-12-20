# `app/extraction/graph.py`

Extraction as a graph. The steps are fixed.

Source: [app/extraction/graph.py](../../../../app/extraction/graph.py)

```mermaid
flowchart TD
    S(["START"]) --> X["extract"]
    X --> RU["apply_rules"]
    RU --> E(["END"])
    B["build_extraction()<br/>run by supervisor/tools.py"] -.-> S
```
