# `app/supervisor/agent.py`

The autonomous supervisor and its safety rules.

Source: [app/supervisor/agent.py](../../../../app/supervisor/agent.py)

```mermaid
flowchart TD
    P["pipeline.run_thread()"] --> S["supervise()"]
    S --> B["build_supervisor()<br/>create_agent + gate + turn limit"]
    B --> M{"model chooses"}
    M -->|extract_disputes| E["extraction agent"]
    M -->|draft_reply| R["reply agent"]
    E --> M
    R --> M
    M -->|done| C{"safety rules"}
    C -->|failed or suspicious, not extracted| X["run_extraction()"]
    C -->|suspicious| D["drop the draft"]
    C --> V["save_draft()"]
    X --> V
    D --> V
    V --> OUT["kept, draft, routing"]
```
