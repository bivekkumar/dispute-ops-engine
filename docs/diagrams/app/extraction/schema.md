# `app/extraction/schema.py`

The form the model fills in.

Source: [app/extraction/schema.py](../../../../app/extraction/schema.py)

```mermaid
flowchart LR
    A["Amount, Date, Layer<br/>raw + value"] --> D["DisputeRecord"]
    D --> L["Disputes<br/>the model's answer"]
    L --> F["flatten()<br/>name and name_raw"]
    F --> R["rules.py"]
    S["Strict<br/>no extra fields"] -.-> D
```
