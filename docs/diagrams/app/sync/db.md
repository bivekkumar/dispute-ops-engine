# `app/sync/db.py`

Creates the database connection.

Source: [app/sync/db.py](../../../../app/sync/db.py)

```mermaid
flowchart LR
    C["config.DatabaseSettings"] --> M["make_engine()"]
    C --> S["ssl_arg()<br/>disable / require / verify-full"]
    S --> M
    M --> E["AsyncEngine"]
    E --> SY["service.py"]
    E --> API["main.sync_status_route()"]
    E --> PG[("PostgreSQL")]
```
