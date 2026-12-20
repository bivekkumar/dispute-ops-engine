# `app/shared/stages.py`

Lets email threads overlap: one thread is parsed while another is being extracted.

Source: [app/shared/stages.py](../../../../app/shared/stages.py)

```mermaid
flowchart TD
    PL["pipeline.run_threads() or sync"] --> ST["Stages()<br/>one per batch"]
    ST --> O["parsing lock<br/>one thread at a time"]
    ST --> E["extractor lock<br/>one thread at a time"]
    O --> PA["parsing/documents.py"]
    E --> N["extraction/nodes.py"]
    N --> TG["together()<br/>run jobs side by side, stop all if one fails"]
    PL --> TG
```
