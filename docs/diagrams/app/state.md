# `app/state.py`

The shared notebook that travels through the graph.

Source: [app/state.py](../../../app/state.py)

```mermaid
flowchart LR
    IN["run_thread()<br/>email, gate"] --> S["ThreadState"]
    SU["supervisor<br/>extract, reply, reason, source"] --> S
    EX["extraction<br/>kept, dropped, warnings"] --> S
    RE["reply<br/>draft_reply, draft_status, reply_error"] --> S
    S --> OUT["ConversationResult"]
```
