# `tests/test_sync_wiring.py`

Checks that the sync gives the mailbox to the pipeline.

Source: [tests/test_sync_wiring.py](../../../tests/test_sync_wiring.py)

```mermaid
flowchart LR
    T["test_processor_receives_the_mail_client()"] --> SV["SyncService._process_group()"]
    E["FakeEngine"] --> SV
    M["FakeMail"] --> SV
    SV --> P["processor()"]
    P --> A["assert: same mailbox object"]
```
