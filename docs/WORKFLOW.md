# How data flows through the system

Each Python file also has [its own diagram](diagrams/README.md).

## 1. The whole journey

```mermaid
flowchart TD
    MB[("Outlook mailbox")] --> OC["shared/outlook.py<br/>thread + PDF files"]
    T["POST /run (main.py)"] --> OC
    S["Scheduled sync (sync/service.py)"] --> OC
    OC --> RT["pipeline.run_thread()"]
    RT --> SU["Supervisor agent"]
    SU <-->|tool: extract_disputes| EX["Extraction agent"]
    SU <-->|tool: draft_reply| RE["Reply agent"]
    SU --> CK["Safety rules in code"]
    CK --> OUT["ConversationResult"]
    CK -.->|if switched on| DR[("Outlook Drafts<br/>never sent")]
    OUT --> J["JSON reply of POST /run"]
    OUT --> DB[("PostgreSQL + S3<br/>scheduled sync")]

    SU <--> LLM["shared/llm.py<br/>every call passes shared/security.py"]
    EX <--> LLM
    RE <--> LLM
    LLM <--> M["AI model"]
```

## 2. One thread, step by step

The supervisor decides which tools to call, and in what order. This shows a dispute that also needs an answer.

```mermaid
sequenceDiagram
    participant C as Caller
    participant S as Supervisor
    participant E as Extraction
    participant R as Reply
    participant M as llm.py + Gate
    C->>S: email
    S->>M: thread text + the two tools
    M-->>S: call extract_disputes
    S->>E: email
    E->>E: read PDFs (vision for scans)
    E->>M: each part of the thread
    M-->>E: dispute records
    opt no UTR found
        E->>M: agent turn with tool
        M-->>E: read document n again
    end
    E->>E: client rules
    E-->>S: records
    S->>M: "1 record kept"
    M-->>S: call draft_reply
    S->>R: email, kept records
    R->>M: thread and records
    M-->>R: draft text
    R-->>S: draft
    S->>M: "Draft written"
    M-->>S: done, with a reason
    S->>S: safety rules, save draft
    S-->>C: result
```

## 3. The agents

The supervisor is a LangChain agent: it loops between the model and its tools until the model is done.

```mermaid
flowchart TD
    START([start]) --> model["supervisor model"]
    model -.->|wants a tool| tools
    tools --> model
    model -.->|done| END([end])
    tools -.->|extract_disputes| read_documents
    tools -.->|draft_reply| write_draft
    subgraph extraction
        read_documents -.->|one per part| extract
        extract --> check
        check -.-> agent
        check -.-> apply_rules
        agent -.-> reread["tools: read_with_vision"]
        reread --> agent
        agent -.-> extract
        agent -.-> apply_rules
    end
    subgraph reply
        write_draft
    end
```

Rules checked in code, whatever the supervisor decides:

| Rule | Where |
| --- | --- |
| No draft for an automated sender | `draft_reply` |
| No draft for suspicious text, even one already written | `draft_reply`, `supervise()` |
| Suspicious text is always extracted | `supervise()` |
| An unusable supervisor answer means: extract | `supervise()` |
| At most 4 supervisor turns; running out counts as an unusable answer | `agent.py` |
| Each agent runs once | `tools.py` |
| Drafts are saved only after every check, and never sent | `supervise()` |

## 4. What travels in the state

The supervisor and the extraction agent each keep their own state, so their chats never mix.

| State | Given | Working notes | Result |
| --- | --- | --- | --- |
| [SupervisorState](../app/supervisor/state.py) | `email`, `gate` | `messages`, `extracted`, `drafted` | `kept`, `dropped`, `warnings`, `draft_reply`, `reply_error` |
| [ExtractionState](../app/extraction/state.py) | `email`, `gate` | `files`, `texts`, `records`, `messages`, `turns`, `reread` | `kept`, `dropped`, `warnings` |

The reply agent reads the supervisor's state.

## 5. The security gate

Every piece of text sent to the model goes through [security.py](../app/shared/security.py).

```mermaid
flowchart LR
    IN["text for the model"] --> L["size limit and<br/>hidden characters"]
    L --> I["prompt-injection check"]
    I --> S["secrets removed"]
    S --> P["personal data masked"]
    P --> M["AI model"]
    M --> R["real values restored"]
    I -.->|suspicious| F["extract, but no draft<br/>needs_human_review"]
```

Pictures of scanned pages are checked for type and size only; their text cannot be checked before sending.

## 6. Scheduled sync and storage

```mermaid
flowchart TD
    A["timer or --once"] --> B["lock the mailbox source"]
    B --> C["find new message IDs"]
    C --> D["claim whole threads"]
    D --> E["service.process_for_sync()"]
    E -->|success| F["files to S3"]
    F --> G["result and records to PostgreSQL"]
    E -->|failed| H["retry later, then needs_review"]
    G --> I["delete expired files, release lock"]
    H --> I
```
