# `app/shared/cleaners.py`

Small helpers that tidy values. Plain code.

Source: [app/shared/cleaners.py](../../../../app/shared/cleaners.py)

```mermaid
flowchart LR
    HTML["HTML email body"] --> CH["clean_html()"] --> OL["outlook.py"]
    RAW["raw text from documents"] --> S["strip_or_none(), upper()"]
    RAW --> CN["clean_number()"] --> AT["_amount_tokens()"]
    RAW --> CI["clean_int()"]
    RAW --> CD["clean_date()"] --> DF["_day_first()"]
    CD --> SF["_strptime_format()"]
    RAW --> M["in_list(), has_prefix(), fullmatch_any()"]
    S --> RU["extraction/rules.py"]
    AT --> RU
    CI --> RU
    DF --> RU
    M --> RU
```
