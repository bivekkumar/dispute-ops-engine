# `app/extraction/nodes.py`

The steps of the extraction agent.

Source: [app/extraction/nodes.py](../../../../app/extraction/nodes.py)

```mermaid
flowchart TD
    RD["read_documents()"] --> PDF["pdf.read_pdf()"]
    RD --> SP["split_into_parts()"]
    SP --> EX["extract()<br/>llm.ask(Disputes)"]
    EX --> CK["check()"]
    CK --> AC{"after_check()"}
    AC --> AG["agent()<br/>llm.ask_with_tools()"]
    AC --> RU["rules()"]
    AG --> AA{"after_agent()"}
    AA -->|tool call| T["tools"]
    T --> AG
    AA -->|re-read| SP
    AA -->|done| RU
    RU --> AR["rules.apply_rules()"]
```
