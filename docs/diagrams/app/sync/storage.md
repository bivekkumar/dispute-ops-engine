# `app/sync/storage.py`

Stores files and notes them in the database.

Source: [app/sync/storage.py](../../../../app/sync/storage.py)

```mermaid
flowchart TD
    SY["service._finalize()"] --> SAVE["save_conversation_files()"]
    SAVE --> H["sha256_hex()"]
    H --> AK["attachment_key()"]
    SAVE --> RK["result_key()"]
    AK --> CK["check_key(), normalize_prefix(), _slug(), _day()"]
    RK --> CK
    AK --> LIVE{"_live_file_id()<br/>already stored?"}
    LIVE -->|no| PUT["S3ObjectStore.put()"]
    SAVE --> DJ["dump_json()"]
    DJ --> PUT
    PUT --> CALL["_call() to boto3"]
    CALL --> S3[("S3 / MinIO")]
    PUT --> REC["record_stored_file()"]
    REC --> PG[("stored_files table")]
    MK["_make_client() and ensure_bucket()"] -.-> CALL
```
