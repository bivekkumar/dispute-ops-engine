# `app/pipeline.py`

Hands one thread to the supervisor and collects the result.

Source: [app/pipeline.py](../../../app/pipeline.py)

```mermaid
flowchart TD
    M["main.py or the scheduled sync"] --> RT["run_thread()"]
    RT --> G["Gate()<br/>one per thread"]
    RT --> SU["supervisor/agent.py: supervise()"]
    SU --> RES["ConversationResult + kept records"]
    PS["process_for_sync()"] --> RT
    PS --> ROW["rules.database_row()"]
```
