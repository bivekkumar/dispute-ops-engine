# `app/supervisor/agent.py`

The autonomous supervisor and its safety rules.

Source: [app/supervisor/agent.py](../../../../app/supervisor/agent.py)

```mermaid
flowchart TD
    P["pipeline.run_thread()"] --> S["supervise()"]
    S --> B["build_supervisor()<br/>create_agent"]
    B --> L["turn_limit()"]
    L --> G["gate_middleware()"]
    G --> M{"model chooses"}
    M -->|parse_documents| P2["parsing"]
    M -->|extract_disputes| E["extraction"]
    M -->|draft_reply| R["reply agent"]
    P2 --> L
    E --> L
    R --> L
    M -->|done| C{"safety rules"}
    L -->|over MAX_TURNS| C
    C -->|failed, suspicious or parsed only, not extracted| X["run_parsing() if needed<br/>run_extraction()"]
    C -->|suspicious| D["drop the draft"]
    C --> V["save_draft()"]
    X --> V
    D --> V
    V --> OUT["kept, draft, routing"]
```
