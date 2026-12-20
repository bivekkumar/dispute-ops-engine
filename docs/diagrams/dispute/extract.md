# `dispute/extract.py`

Turns text into records, splitting long threads.

Source: [dispute/extract.py](../../../dispute/extract.py)

```mermaid
flowchart TD
    T["tools.extract_records_tool"] --> EC["extract_conversation()"]
    EC --> AC["assemble_context()<br/>bodies + document texts"]
    AC --> ET["estimate_tokens()"]
    ET --> Q{"fits in one request?"}
    Q -->|yes| ONE["extract_records()"]
    Q -->|no| PLAN["_plan() with _split() and _lines()"]
    ONE -->|too large| PLAN
    PLAN --> PART["render_part()"]
    PART --> ONE2["extract_records() per part"]
    ONE2 -->|still too large| HALF["_halve()"]
    HALF --> PART
    ONE --> LLM["llm.structured()"]
    ONE2 --> LLM
    LLM -->|bad shape| REPAIR["repair model, one try"]
    LLM --> FLAT["_flatten()"]
    REPAIR --> FLAT
    FLAT --> RES["ExtractionResult<br/>records merged in order"]
    PR["render_extraction_prompt()"] --> LLM
```
