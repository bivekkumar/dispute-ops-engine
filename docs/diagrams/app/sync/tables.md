# `app/sync/tables.py`

The database tables and how they link.

Source: [app/sync/tables.py](../../../../app/sync/tables.py)

```mermaid
erDiagram
    mail_sources ||--|| sync_state : "has one"
    mail_sources ||--o{ sync_runs : "has"
    mail_sources ||--o{ emails : "contains"
    emails ||--o{ email_attempts : "tried as"
    sync_runs ||--o{ extraction_results : "produces"
    extraction_results ||--o{ stored_files : "saves"
    extraction_results ||--o{ dispute_records : "keeps"
```
