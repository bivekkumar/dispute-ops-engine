# `app/supervisor/state.py`

The supervisor's notebook.

Source: [app/supervisor/state.py](../../../../app/supervisor/state.py)

```mermaid
flowchart LR
    A["AgentState<br/>messages"] --> S["SupervisorState"]
    IN["email, gate"] --> S
    E["extract_disputes<br/>extracted, kept, dropped, warnings"] --> S
    R["draft_reply<br/>drafted, draft_reply, reply_error"] --> S
```
