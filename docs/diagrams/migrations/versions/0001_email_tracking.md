# `migrations/versions/0001_email_tracking.py`

The first database version.

Source: [migrations/versions/0001_email_tracking.py](../../../../migrations/versions/0001_email_tracking.py)

```mermaid
flowchart TD
    UP["upgrade()"] --> H["_id(), _now(), _ts()"]
    UP --> A["mail_sources"]
    A --> B["sync_state and sync_runs"]
    B --> C["extraction_results"]
    C --> D["emails and email_attempts"]
    D --> E["stored_files"]
    DOWN["downgrade()"] -.->|removes| A
```
