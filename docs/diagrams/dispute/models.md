# `dispute/models.py`

The shapes of the data that moves through the system.

Source: [dispute/models.py](../../../dispute/models.py)

```mermaid
flowchart TD
    OL["outlook.py"] --> SD["SourceDocument"]
    SD --> SM["SourceMessage"]
    SM --> CB["ConversationBundle"]
    CB --> AG["agents"]
    FS["FieldSpec<br/>client extra fields"] --> B["build_extraction_schema()"]
    STD["StandardDisputeRecord<br/>Extracted: raw + value"] --> B
    B --> C["_build_cached() and _pascal()"]
    C --> RF["render_field_docs()"]
    C --> ES["ExtractionSchema"]
    RF --> ES
    ES --> LLM["AI answers in this shape"]
    LLM --> TD["to_storage_dict()<br/>name and name_raw"]
    TD --> TEN["tenant.py"]
```
