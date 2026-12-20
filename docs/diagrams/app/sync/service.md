# `app/sync/service.py`

The scheduled run, step by step.

Source: [app/sync/service.py](../../../../app/sync/service.py)

```mermaid
flowchart TD
    M["main() or run_scheduler()"] --> O["open_sync_service()"]
    O --> RF["run_forever()"]
    RF --> R["run_once()"]
    R --> ES["ensure_source()"]
    ES --> AQ["_acquire() lock"]
    AQ --> SW["_sweep_leases()"]
    SW --> D["_discover() and _scan()"]
    D --> CL["_claim() whole threads"]
    CL --> TG["up to 3 threads side by side"]
    TG --> RN["_renew() lock"]
    RN --> PG["_process_group()"]
    PG --> FC["mail.fetch_conversation()"]
    FC --> PROC["processor: process_for_sync()"]
    PROC --> RT["pipeline.run_thread()"]
    PROC --> KR["kept_row()"]
    PROC --> FIN["_finalize()"]
    FIN --> FILES["storage.save_conversation_files()"]
    FIN --> UP["upsert_dispute_records()"]
    UP --> CO["_coerce() types"]
    PG -->|error| FAIL["_fail() and _backoff()"]
    FIN --> CA["_close_attempt()"]
    R --> RET["sweep_retention()"]
    R -->|run crashed| UN["_unclaim()"]
    R --> REL["_release() lock"]
    API["GET /sync/status"] --> SS["sync_status()"]
```
