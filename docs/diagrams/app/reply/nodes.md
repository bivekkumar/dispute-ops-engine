# `app/reply/nodes.py`

Write the draft, then optionally save it. Nothing is sent.

Source: [app/reply/nodes.py](../../../../app/reply/nodes.py)

```mermaid
flowchart TD
    W["write_draft()"] --> R["render_thread() + kept records"]
    R --> A["llm.ask(Draft)"]
    A -->|error| ER["reply_error"]
    A --> I{"injection suspected?"}
    I -->|yes| X["discard the draft"]
    I -->|no| D["draft_reply"]
    D --> S["save_draft()"]
    S --> Q{"SAVE_DRAFTS_TO_OUTLOOK?"}
    Q -->|yes| O["OutlookClient.save_reply_draft()"]
    Q -->|no| END["keep in the result only"]
```
