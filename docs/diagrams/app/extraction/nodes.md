# `app/extraction/nodes.py`

The steps of extraction.

Source: [app/extraction/nodes.py](../../../../app/extraction/nodes.py)

```mermaid
flowchart TD
    RD["read_documents()"] --> PDF["pdf.read_pdf()"]
    RD --> SP["split_into_parts()"]
    SP --> EX["extract()<br/>llm.ask(Disputes)"]
    EX --> CK["check()"]
    CK --> AC{"after_check()"}
    AC -->|no UTR, not tried| RV["read_again_with_vision()"]
    RV --> PV["pdf.read_pdf(force_vision=True)"]
    RV --> AR{"after_retry()"}
    AR -->|improved| SP
    AR -->|nothing new| RU["rules()"]
    AC -->|otherwise| RU
    RU --> APR["rules.apply_rules()"]
```
