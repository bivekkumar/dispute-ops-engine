# How data flows through the system

Each Python file also has [its own diagram](diagrams/README.md).

## 1. The whole journey

```mermaid
flowchart TD
    MB[("Outlook mailbox")] --> OC["shared/outlook.py<br/>thread + PDF files"]
    T["POST /run (main.py)"] --> OC
    S["Scheduled sync (sync/service.py)"] --> OC
    OC --> RT["graph.run_thread()"]
    RT --> SU["Supervisor subgraph"]
    SU -->|extract| EX["Extraction subgraph"]
    SU -->|reply only| RE["Reply subgraph"]
    SU -->|neither| OUT
    EX -->|reply wanted| RE
    EX --> OUT["ConversationResult"]
    RE --> OUT
    RE -.->|if switched on| DR[("Outlook Drafts<br/>never sent")]
    OUT --> J["JSON reply of POST /run"]
    OUT --> DB[("PostgreSQL + S3<br/>scheduled sync")]

    SU <--> LLM["shared/llm.py<br/>every call passes shared/security.py"]
    EX <--> LLM
    RE <--> LLM
    LLM <--> M["AI model"]
```

## 2. One thread, step by step

```mermaid
sequenceDiagram
    participant C as Caller
    participant G as graph.py
    participant S as Supervisor
    participant E as Extraction
    participant R as Reply
    participant M as llm.py + Gate
    C->>G: run_thread(email)
    G->>S: email, gate
    S->>M: thread text
    M-->>S: extract?, reply?
    opt extract
        G->>E: email
        E->>E: read PDFs (vision for scans)
        E->>M: each part of the thread
        M-->>E: dispute records
        opt no UTR found
            E->>M: agent turn with tool
            M-->>E: read document n again
        end
        E->>E: client rules
    end
    opt reply, and nothing suspicious
        G->>R: email, kept records
        R->>M: thread and records
        M-->>R: draft text
    end
    G-->>C: result
```

## 3. The graph

This is what LangGraph runs. Dotted arrows are choices.

```mermaid
flowchart TD
    START([start]) --> decide
    subgraph supervisor
        decide
    end
    subgraph extraction
        read_documents -.->|one per part| extract
        extract --> check
        check -.-> agent
        check -.-> apply_rules
        agent -.-> tools
        tools --> agent
        agent -.-> extract
        agent -.-> apply_rules
    end
    subgraph reply
        write_draft --> save_draft
    end
    decide -.-> read_documents
    decide -.-> write_draft
    decide -.-> END([end])
    apply_rules -.-> write_draft
    apply_rules -.-> END
    save_draft --> END
```

## 4. What travels in the state

| Written by | Fields |
| --- | --- |
| Caller | `email` (thread and PDF bytes), `gate` |
| Supervisor | `extract`, `reply`, `reason`, `source` |
| Extraction | `kept`, `dropped`, `warnings` |
| Reply | `draft_reply`, `draft_status`, `reply_error` |

Inside extraction there are also `files`, `texts`, `records`, `messages`, `turns` and `reread`.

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
    D --> E["graph.process_for_sync()"]
    E -->|success| F["files to S3"]
    F --> G["result and records to PostgreSQL"]
    E -->|failed| H["retry later, then needs_review"]
    G --> I["delete expired files, release lock"]
    H --> I
```
