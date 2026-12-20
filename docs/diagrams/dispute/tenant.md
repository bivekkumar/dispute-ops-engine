# `dispute/tenant.py`

The client rules applied to every extracted record.

Source: [dispute/tenant.py](../../../dispute/tenant.py)

```mermaid
flowchart TD
    IN["records from extraction"] --> AW["apply_wrapper()"]
    AW --> N["normalize()"]
    N --> V{"validate()"}
    V -->|Drop| DR["DroppedRecord with reason"]
    V -->|Keep| D["derive()"]
    D --> K{"dedupe_key() seen before?"}
    K -->|yes| DUP["counted as duplicate"]
    K -->|no| KR["KeptRecord"]
    KR --> WO["WrapperOutcome"]
    DR --> WO
    DUP --> WO
    WO --> TO["to_output() and to_portal_names()"]
    TO --> OUT["client field names"]
    AC["AcmeWrapper<br/>accounts, IFSC, UTR rules"] -.-> AW
    TK["toolkit.py cleaners and _prefer()"] -.-> N
```
