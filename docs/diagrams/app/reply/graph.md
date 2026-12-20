# `app/reply/graph.py`

The reply agent as a graph.

Source: [app/reply/graph.py](../../../../app/reply/graph.py)

```mermaid
flowchart LR
    B["build_reply()"] -.-> S
    S(["START"]) --> W["write_draft"] --> V["save_draft"] --> E(["END"])
```
