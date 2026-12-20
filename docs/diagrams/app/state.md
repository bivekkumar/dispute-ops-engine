# `app/state.py`

The notebook shared with the extraction and reply agents.

Source: [app/state.py](../../../app/state.py)

```mermaid
flowchart LR
    IN["supervisor<br/>email, gate"] --> S["ThreadState"]
    EX["extraction<br/>kept, dropped, warnings"] --> S
    RE["reply<br/>draft_reply, draft_status, reply_error"] --> S
    S --> OUT["back to the supervisor"]
```
