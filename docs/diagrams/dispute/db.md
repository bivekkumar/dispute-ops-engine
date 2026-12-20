# `dispute/db.py`

Creates the database connection.

Source: [dispute/db.py](../../../dispute/db.py)

```mermaid
flowchart LR
    C["config.DatabaseSettings"] --> M["make_engine()"]
    C --> S["ssl_arg()<br/>disable / require / verify-full"]
    S --> M
    M --> E["AsyncEngine"]
    E --> SY["sync.py"]
    E --> API["api.sync_status_route()"]
    E --> PG[("PostgreSQL")]
```
