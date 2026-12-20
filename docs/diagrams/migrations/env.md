# `migrations/env.py`

How Alembic connects and applies changes.

Source: [migrations/env.py](../../../migrations/env.py)

```mermaid
flowchart TD
    CMD["alembic upgrade head"] --> Q{"--sql flag?"}
    Q -->|yes| OFF["run_migrations_offline()"]
    Q -->|no| ON["run_migrations_online()"]
    ON --> U["_database_url() and _ssl_arg()"]
    U --> RO["_run_online()"]
    OFF --> CF["_configure() with include_name()"]
    RO --> CF
    CF --> RUN["_run()<br/>create schema, apply versions"]
    RUN --> PG[("PostgreSQL, or printed SQL")]
```
