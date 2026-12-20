# `dispute/security.py`

Checks everything sent to the AI model.

Source: [dispute/security.py](../../../dispute/security.py)

```mermaid
flowchart TD
    IN["agents, OCR, agent loop"] --> SP["SecureProvider<br/>structured() / converse()"]
    SP --> IMG{"image type and size ok?"}
    IMG -->|no| REJ["InputTooLargeError"]
    IMG -->|yes| CL["clean()<br/>length limit, hidden characters"]
    CL --> INJ["looks_like_injection()"]
    INJ --> SEC["_remove_secrets()<br/>_passes_luhn() for cards"]
    SEC --> PII["_mask_personal()<br/>placeholders"]
    PII --> LLM["llm.py: AI model"]
    LLM --> RST["restore()<br/>real values back"]
    RST --> IN
    INJ -.->|flag| REP["report()"]
    REP --> API["api._process: extract, no draft,<br/>needs_human_review"]
```
