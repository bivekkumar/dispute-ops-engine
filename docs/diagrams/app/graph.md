# `app/graph.py`

The whole system: the three agents joined into one graph.

Source: [app/graph.py](../../../app/graph.py)

```mermaid
flowchart TD
    M["main.py or the scheduled sync"] --> RT["run_thread()"]
    RT --> G["Gate()<br/>one per thread"]
    RT --> ST(["START"])
    ST --> SU["supervisor subgraph"]
    SU --> A{"after_supervisor()"}
    A -->|extract| EX["extraction subgraph"]
    A -->|reply only| RE["reply subgraph"]
    A -->|neither| END(["END"])
    EX --> B{"after_extraction()"}
    B -->|reply wanted, text not suspicious| RE
    B -->|otherwise| END
    RE --> END
    END --> RES["ConversationResult + kept records"]
    PS["process_for_sync()"] --> RT
    PS --> ROW["rules.database_row()"]
    BG["build_graph()"] -.->|builds once| ST
```
