# `app/shared/email.py`

The shape of an email thread.

Source: [app/shared/email.py](../../../../app/shared/email.py)

```mermaid
flowchart LR
    OL["outlook.py"] --> B["ConversationBundle"]
    M["SourceMessage"] --> B
    D["SourceDocument"] --> M
    B --> R["render_thread()"]
    R -->|latest messages| SU["supervisor and reply"]
    R -->|full=True| EX["extraction"]
```
