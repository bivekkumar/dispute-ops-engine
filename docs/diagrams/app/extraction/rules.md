# `app/extraction/rules.py`

The client's rules. Plain code, no AI.

Source: [app/extraction/rules.py](../../../../app/extraction/rules.py)

```mermaid
flowchart TD
    IN["records"] --> A["apply_rules()"]
    A --> C["clean()"]
    C --> W{"why_drop()"}
    W -->|missing_utr, invalid_utr, account_guard| D["dropped"]
    W -->|ok| DU{"UTR seen before?"}
    DU -->|yes| SK["skip"]
    DU -->|no| F["add_fixed_values()"]
    F --> N["PORTAL_NAMES"]
    N --> K["kept"]
    K --> R["database_row()"] --> KR["sync.service.kept_row()"]
```
