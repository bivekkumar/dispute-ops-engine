# `app/supervisor/tools.py`

The supervisor's three tools: parse, extract, reply.

Source: [app/supervisor/tools.py](../../../../app/supervisor/tools.py)

```mermaid
flowchart TD
    P["parse_documents()"] --> RP["run_parsing()"] --> PD["parsing/documents.read_documents()"]
    PD --> ANS["answer()<br/>counts only to the supervisor"]
    A["extract_disputes()"] --> A1{"documents parsed?"}
    A1 -->|no| NO["refuse"]
    A1 -->|yes| RX["run_extraction()"] --> EX["extraction subgraph"]
    EX --> U{"any UTR?"}
    U -->|no| V["read_documents(force_vision=True)<br/>then extract once more"]
    V --> ANS
    U -->|yes| ANS
    B["draft_reply()"] --> B1{"suspicious or automated sender?"}
    B1 -->|yes| NO
    B1 -->|no| W["reply.agent.write_draft()"]
    W --> ANS
    NO --> ANS
```
