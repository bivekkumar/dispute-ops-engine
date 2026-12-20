# `tests/test_outlook_drafts.py`

Checks draft saving against a fake server.

Source: [tests/test_outlook_drafts.py](../../../tests/test_outlook_drafts.py)

```mermaid
flowchart LR
    T["test functions"] --> S["save()"]
    S --> C["OutlookClient.save_reply_draft()"]
    C --> H["fake handler()"]
    H --> A["assert: saved, exists or permission error"]
```
