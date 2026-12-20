# `app/supervisor/tools.py`

The supervisor's two tools. Each runs another agent.

Source: [app/supervisor/tools.py](../../../../app/supervisor/tools.py)

```mermaid
flowchart TD
    A["extract_disputes()"] --> A1{"already done?"}
    A1 -->|no| RX["run_extraction()"] --> EX["extraction subgraph"]
    EX --> ANS["answer()<br/>counts only to the supervisor"]
    B["draft_reply()"] --> B1{"suspicious or automated sender?"}
    B1 -->|yes| NO["refuse"]
    B1 -->|no| W["reply.agent.write_draft()"]
    W --> ANS
    NO --> ANS
```
