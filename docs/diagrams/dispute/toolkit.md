# `dispute/toolkit.py`

Pure helpers that clean values. No network, no database.

Source: [dispute/toolkit.py](../../../dispute/toolkit.py)

```mermaid
flowchart LR
    RAW["raw text from documents"] --> S["strip_or_none(), upper(), lower()"]
    HTML["HTML email body"] --> CH["clean_html()"]
    RAW --> CN["clean_number()"]
    CN --> AT["_amount_tokens()"]
    RAW --> CI["clean_int()"]
    RAW --> CD["clean_date()"]
    CD --> DF["_day_first()"]
    CD --> SF["_strptime_format()"]
    RAW --> M["in_list(), has_prefix(), has_suffix()<br/>contains_any(), fullmatch_any(), search_any()"]
    CH --> OL["outlook.py"]
    CN --> TEN["tenant.py"]
    CI --> TEN
    CD --> TEN
    S --> TEN
    M --> TEN
```
