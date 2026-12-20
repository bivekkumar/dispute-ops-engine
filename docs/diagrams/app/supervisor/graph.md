# `app/supervisor/graph.py`

The supervisor as a graph.

Source: [app/supervisor/graph.py](../../../../app/supervisor/graph.py)

```mermaid
flowchart LR
    B["build_supervisor()"] -.-> S
    S(["START"]) --> D["decide"] --> E(["END"])
```
