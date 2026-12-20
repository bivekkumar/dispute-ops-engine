# `app/shared/security.py`

Checks everything sent to the AI model.

Source: [app/shared/security.py](../../../../app/shared/security.py)

```mermaid
flowchart TD
    IN["llm.ask() and llm.gate_middleware()"] --> IMG["check_image()<br/>type and size"]
    IN --> CL["Gate.clean()<br/>length limit, hidden characters"]
    CL --> INJ["looks_like_injection()"]
    INJ --> SEC["_remove_secrets()<br/>_passes_luhn() for cards"]
    SEC --> PII["_mask_personal()<br/>placeholders"]
    PII --> LLM["AI model"]
    LLM --> RST["Gate.restore()<br/>real values back"]
    PII -.-> NOTE["Gate.add_note()"]
    INJ -.->|flag| REP["Gate.report()"]
    REP --> G["graph: no draft, needs_human_review"]
```
