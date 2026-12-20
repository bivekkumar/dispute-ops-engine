# `app/supervisor/state.py`

The supervisor's notebook.

Source: [app/supervisor/state.py](../../../../app/supervisor/state.py)

```mermaid
flowchart LR
    A["AgentState<br/>messages"] --> S["SupervisorState"]
    X["ExtractionResult<br/>kept, dropped"] --> S
    IN["email, gate"] --> S
    P["parse_documents<br/>parsed, documents, warnings"] --> S
    E["extract_disputes<br/>extracted"] --> S
    R["draft_reply<br/>drafted, draft_reply, reply_error"] --> S
```
