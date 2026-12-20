# `tests/test_tenant_rules.py`

Checks the Acme rules.

Source: [tests/test_tenant_rules.py](../../../tests/test_tenant_rules.py)

```mermaid
flowchart LR
    R["record()"] --> A["apply()"]
    A --> W["tenant.apply_wrapper()"]
    W --> C["assert: kept, dropped, duplicates, amounts"]
```
