# `app/config.py`

Reads settings from the environment.

Source: [app/config.py](../../../app/config.py)

```mermaid
flowchart LR
    ENV[".env file and environment variables"] --> H["_env() _bool()"]
    H --> OS["OutlookSettings"]
    H --> S["Settings<br/>mailbox, model endpoint, draft switch"]
    H --> DB["DatabaseSettings"]
    H --> ST["StorageSettings"]
    H --> SC["SchedulerSettings<br/>on/off + fixed timings"]
    OS --> S
    S --> SY["SyncSettings"]
    DB --> SY
    ST --> SY
    SC --> SY
    LS["load_settings()"] --> S
    LSS["load_sync_settings()"] --> SY
    S --> API["main.py"]
    SY --> SYNC["sync/service.py"]
```
