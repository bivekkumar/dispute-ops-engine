# `app/pipeline.py`

Hands email threads to the supervisor and collects the results.

Source: [app/pipeline.py](../../../app/pipeline.py)

```mermaid
flowchart TD
    M["main.py"] --> RS["run_threads()<br/>up to 3 threads, shared Stages"]
    RS --> RT["run_thread()"]
    SY["sync/service.py"] --> RT
    RT --> G["Gate()<br/>one per thread"]
    RT --> SU["supervisor/agent.py: supervise()"]
    SU --> RES["ConversationResult + kept records"]
```
