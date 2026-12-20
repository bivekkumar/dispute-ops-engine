# `dispute/agents/extraction.py`

Simple path first; the model-driven loop only for hard cases.

Source: [dispute/agents/extraction.py](../../../../dispute/agents/extraction.py)

```mermaid
flowchart TD
    A["api._extract"] --> O["orchestrate()"]
    O --> FL["deterministic_floor().floor()<br/>read every document, extract once"]
    FL --> T["ToolRegistry<br/>read_document, extract_dispute_records"]
    T --> ST["RunState<br/>texts, records, difficulties"]
    ST --> D{"is_difficult()?"}
    D -->|no| R1["_result(deterministic)"]
    D -->|yes| RUN["run_conversation()"]
    RUN --> B{"_budget_exceeded()?"}
    B -->|yes| F["_finish_on_budget()"]
    B -->|no| C["llm.converse()"]
    C --> Q{"tool calls?"}
    Q -->|yes| ONE["_run_one_tool()<br/>_fingerprint() blocks repeats"]
    ONE --> T
    ONE --> B
    Q -->|no, already extracted| R2["_result(completed)"]
    Q -->|no, nothing extracted| NUDGE["ask it to extract"]
    NUDGE --> B
    R1 --> OUT["OrchestratorResult"]
    R2 --> OUT
    F --> OUT
```
