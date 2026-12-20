# `app/extraction/nodes.py`

The steps of extraction.

Source: [app/extraction/nodes.py](../../../../app/extraction/nodes.py)

```mermaid
flowchart TD
    IN["given: email, parsed documents"] --> EX["extract()<br/>holds the extractor lock"]
    EX --> SP["split_into_parts()"]
    SP --> ASK["llm.ask(Disputes)<br/>one per part, side by side"]
    ASK --> RU["rules()"]
    RU --> APR["rules.apply_rules()"]
    APR --> OUT["kept, dropped, found_utr"]
```
