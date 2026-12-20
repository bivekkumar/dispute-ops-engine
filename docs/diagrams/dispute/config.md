# `dispute/config.py`

Reads the environment into typed settings objects.

Source: [dispute/config.py](../../../dispute/config.py)

```mermaid
flowchart LR
    ENV[".env file and environment variables"] --> H["_env() _int() _bool()<br/>_minutes_list() _at_least()"]
    H --> OS["OutlookSettings"]
    H --> S["Settings<br/>models, OCR, limits"]
    H --> DB["DatabaseSettings"]
    H --> ST["StorageSettings"]
    H --> SC["SchedulerSettings"]
    OS --> S
    S --> SY["SyncSettings"]
    DB --> SY
    ST --> SY
    SC --> SY
    LS["load_settings()"] --> S
    LSS["load_sync_settings()"] --> SY
    S --> API["api.py"]
    SY --> SYNC["sync.py"]
```
