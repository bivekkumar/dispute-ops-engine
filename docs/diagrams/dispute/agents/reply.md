# `dispute/agents/reply.py`

Writes a draft answer. Nothing here sends email.

Source: [dispute/agents/reply.py](../../../../dispute/agents/reply.py)

```mermaid
flowchart TD
    A["api._process"] --> C{"is_automated_sender()?"}
    C -->|yes| SKIP["no draft"]
    C -->|no| D["draft_reply()"]
    B["ConversationBundle"] --> RC["supervisor.render_conversation()"]
    RC --> D
    REC["kept records, if any"] --> D
    CL["company name and signature<br/>from tenant.py"] --> D
    D --> LLM["llm.structured()<br/>answer shape: _Reply"]
    LLM --> OUT["draft body text"]
    OUT --> RES["ConversationResult.draft_reply"]
    RES -.->|SAVE_DRAFTS_TO_OUTLOOK| OL["outlook.save_reply_draft()"]
```
