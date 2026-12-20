# `dispute/api.py`

The web routes and the pipeline that connects the agents.

Source: [dispute/api.py](../../../dispute/api.py)

```mermaid
flowchart TD
    subgraph Routes
        H["GET /health<br/>health()"]
        P["GET /outlook/ping<br/>outlook_ping()"]
        S["GET /sync/status<br/>sync_status_route()"]
        RUN["POST /run<br/>run()"]
    end
    LIFE["lifespan()"] -.->|scheduler enabled| SCH["sync.run_scheduler()"]
    H --> CFG["config.load_settings()"]
    P --> OL["outlook.OutlookClient"]
    S --> DB["sync.sync_status()"]
    RUN --> FETCH["OutlookClient.fetch()"]
    FETCH --> PC["process_conversation()"]
    SCH --> PS["process_for_sync()"]
    PC --> PR["_process()"]
    PS --> PR
    PR --> GATE["security.SecureProvider<br/>wraps every model call"]
    GATE --> ROUTE["supervisor.route()"]
    ROUTE -->|extract| EX["_extract()"]
    EX --> UD["unique_documents()"]
    UD --> ORC["extraction.orchestrate()"]
    ORC --> TEN["tenant.apply_wrapper()"]
    TEN --> RES["ConversationResult"]
    ROUTE -->|reply| REP["_reply()"]
    TEN -.->|kept records| REP
    REP --> RES
    PR -->|supervisor error| FAIL["_failed()"]
    FAIL --> RES
    RES --> OUT1["RunResponse JSON"]
    RES --> OUT2["Processed + KeptRow for sync"]
```
