# How data flows through the system

Each Python file also has [its own diagram](diagrams/README.md).

## 1. The whole journey

```mermaid
flowchart TD
    MB[("Outlook mailbox")] --> OC["shared/outlook.py<br/>thread + PDF files"]
    T["POST /run (main.py)"] --> OC
    S["Scheduled sync (sync/service.py)"] --> OC
    OC --> RT["pipeline.run_thread()<br/>several threads overlap"]
    RT --> SU["Supervisor agent"]
    SU <-->|tool: parse_documents| PA["Document parsing"]
    SU <-->|tool: extract_disputes| EX["Extraction"]
    SU <-->|tool: draft_reply| RE["Reply agent"]
    SU --> CK["Safety rules in code"]
    CK --> OUT["ConversationResult"]
    CK -.->|if switched on| DR[("Outlook Drafts<br/>never sent")]
    OUT --> J["JSON reply of POST /run"]
    OUT --> DB[("PostgreSQL + S3<br/>scheduled sync")]

    SU <--> LLM["shared/llm.py<br/>every call passes shared/security.py"]
    PA <--> LLM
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
    participant P as Parsing
    participant E as Extraction
    participant R as Reply
    participant M as llm.py + Gate
    C->>S: email
    S->>M: thread text + the three tools
    M-->>S: call parse_documents
    S->>P: email
    P->>P: read PDFs (text layer, then Tesseract)
    opt Tesseract unsure
        P->>M: page picture
        M-->>P: text
    end
    P-->>S: text of each document
    S->>M: "1 document parsed"
    M-->>S: call extract_disputes
    S->>E: email + parsed documents
    E->>M: each part of the thread
    M-->>E: dispute records
    E->>E: client rules
    E-->>S: records
    opt no UTR found
        S->>P: parse again with vision
        P->>M: every page as a picture
        M-->>P: new text
        P-->>S: text of each document
        S->>E: extract once more
        E-->>S: records
    end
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

The supervisor is the only agent: it loops between the model and its tools until the model is done.
Parsing, extraction and reply are fixed steps it calls.

```mermaid
flowchart TD
    START([start]) --> model["supervisor model"]
    model -.->|wants a tool| tools
    tools --> model
    model -.->|done| END([end])
    tools -.->|parse_documents| read_documents
    tools -.->|extract_disputes| extract
    tools -.->|draft_reply| write_draft
    subgraph parsing
        read_documents
    end
    subgraph extraction
        extract --> apply_rules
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
| Nothing is extracted before the documents are parsed | `extract_disputes` |
| Parsed documents are always extracted | `supervise()` |
| No UTR: parse again with vision, extract once more | `run_extraction()` |
| An unusable supervisor answer means: extract | `supervise()` |
| At most 5 supervisor turns; running out counts as an unusable answer | `agent.py` |
| Each tool runs once | `tools.py` |
| Drafts are saved only after every check, and never sent | `supervise()` |

## 4. How threads overlap

Parsing and the extractor each take one thread at a time, but they work at the same time:
while one thread is being extracted, the next one is already being read.

```mermaid
gantt
    title Three threads
    dateFormat X
    axisFormat %s
    section Parsing
    thread 1 :0, 3
    thread 2 :3, 6
    thread 3 :6, 9
    section Extractor
    thread 1 :3, 5
    thread 2 :6, 8
    thread 3 :9, 11
```

- Nothing is split by document: the extractor always gets a complete thread.
- The first thread waits for its own parsing, so one thread alone is not faster.
- At most 3 threads are in progress at once. The scheduled sync saves them one at a time.
- The locks are in [stages.py](../app/shared/stages.py).

## 5. What travels in the state

The supervisor and extraction each keep their own state. Parsing is plain functions, so it has none.

| State | Given | Working notes | Result |
| --- | --- | --- | --- |
| [SupervisorState](../app/supervisor/state.py) | `email`, `gate` | `messages`, `parsed`, `documents`, `extracted`, `drafted` | `kept`, `dropped`, `warnings`, `draft_reply`, `reply_error` |
| [ExtractionState](../app/extraction/state.py) | `email`, `gate`, `documents` | `records` | `kept`, `dropped`, `found_utr` |

The reply step reads the supervisor's state.

## 6. The security gate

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

## 7. Scheduled sync and storage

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
