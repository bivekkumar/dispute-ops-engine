# `app/main.py`

The web API.

Source: [app/main.py](../../../app/main.py)

```mermaid
flowchart TD
    L["lifespan()"] -->|SCHEDULER_ENABLED| SCH["run_scheduler()"]
    H["GET /health"] --> CFG["load_settings()"]
    P["GET /outlook/ping"] --> OC["OutlookClient.ping()"]
    SS["GET /sync/status"] --> ST["sync_status()"] --> DB[("PostgreSQL")]
    R["POST /run"] --> F["OutlookClient.fetch()"]
    F --> RT["pipeline.run_threads()<br/>threads overlap"]
    RT --> OUT["RunResponse"]
```
