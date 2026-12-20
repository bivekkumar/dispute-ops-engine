# `app/reply/agent.py`

The reply agent: writes a draft, and saves it if switched on. Nothing is sent.

Source: [app/reply/agent.py](../../../../app/reply/agent.py)

```mermaid
flowchart TD
    T["supervisor tool: draft_reply"] --> W["write_draft()"]
    W --> R["render_thread() + kept records"]
    R --> A["llm.ask(Draft)"]
    A -->|error| ER["reply_error"]
    A --> I{"injection suspected?"}
    I -->|yes| X["discard the draft"]
    I -->|no| D["draft_reply"]
    D --> SV["supervise(), after all checks"]
    SV --> S["save_draft()"]
    S --> Q{"SAVE_DRAFTS_TO_OUTLOOK?"}
    Q -->|yes| O["OutlookClient.save_reply_draft()"]
    Q -->|no| END["keep in the result only"]
```
