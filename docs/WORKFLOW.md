# Technical workflow: how the data moves

Three views of the same system. For one diagram per Python file, see [diagrams/](diagrams/README.md).

## 1. End to end, by module and function

The labels on the arrows name the data being passed.

```mermaid
flowchart TD
    subgraph SRC["Sources and triggers"]
        MB[("Outlook mailbox")]
        U["User: POST /run"]
        TM["Timer or CLI"]
    end

    subgraph ENTRY["Entry points"]
        RUN["api.py: run()"]
        SY["sync.py: run_once()<br/>lock, discover, claim"]
    end

    subgraph ING["Ingestion"]
        OL["outlook.py: fetch() / fetch_conversation()"]
        CB["models.py: ConversationBundle<br/>+ PDF bytes"]
    end

    PIPE["api.py: _process()"]

    subgraph SUP["Agent 1: supervisor"]
        RT["supervisor.py: route()"]
    end

    subgraph EXT["Agent 2: extraction"]
        UD["api.py: unique_documents()"]
        OR["extraction.py: orchestrate()"]
        TL["tools.py: read_document /<br/>extract_dispute_records"]
        OCR["ocr.py: extract_text()"]
        EX["extract.py: extract_conversation()"]
    end

    subgraph RULES["Client rules"]
        TN["tenant.py: apply_wrapper()"]
        TK["toolkit.py: clean_number(), clean_date()"]
    end

    subgraph REP["Agent 3: draft reply"]
        DR["reply.py: draft_reply()"]
    end

    SEC["security.py: SecureProvider<br/>limits, redact, mask, injection check"]
    LLM["llm.py: structured() / converse()"]
    MODEL["AI model endpoint"]

    subgraph OUT["Outputs"]
        JSON["JSON response"]
        DRAFT["Outlook Drafts folder"]
        PG[("PostgreSQL: dispute schema")]
        S3[("S3 / MinIO")]
    end

    U --> RUN
    TM --> SY
    RUN --> OL
    SY --> OL
    MB -->|emails and attachments| OL
    OL --> CB
    CB -->|one thread| PIPE
    PIPE -->|subject, bodies, file names| RT
    RT -->|Route: extract, reply| PIPE
    PIPE -->|if extract| UD
    UD -->|unique PDFs| OR
    OR -->|tool calls| TL
    TL -->|PDF bytes| OCR
    OCR -->|document text| TL
    TL -->|bodies + text| EX
    EX -->|raw records| OR
    OR -->|records| TN
    TK -.-> TN
    TN -->|kept and dropped records| PIPE
    PIPE -->|if reply: thread + kept records| DR
    DR -->|draft text| PIPE
    RT --> SEC
    OR --> SEC
    OCR --> SEC
    EX --> SEC
    DR --> SEC
    SEC --> LLM
    LLM <--> MODEL
    PIPE -->|ConversationResult| JSON
    PIPE -->|Processed + KeptRow| SY
    PIPE -.->|save_reply_draft, optional| DRAFT
    SY -->|status, records| PG
    SY -->|result JSON, PDFs| S3
```

## 2. One `POST /run`, in time order

```mermaid
sequenceDiagram
    actor User
    participant API as api.py
    participant Mail as outlook.py
    participant Sup as supervisor.py
    participant Ext as extraction.py
    participant Ten as tenant.py
    participant Rep as reply.py
    participant LLM as llm.py

    User->>API: POST /run
    API->>Mail: fetch()
    Mail-->>API: list of FetchedConversation
    loop each thread
        API->>Sup: route(bundle)
        Sup->>LLM: structured()
        LLM-->>Sup: extract, reply, reason
        Sup-->>API: Route
        opt extract
            API->>Ext: orchestrate()
            Ext->>LLM: extract (and converse for hard cases)
            Ext-->>API: raw records
            API->>Ten: apply_wrapper()
            Ten-->>API: kept and dropped
        end
        opt reply
            API->>Rep: draft_reply()
            Rep->>LLM: structured()
            Rep-->>API: draft text
            API->>Mail: save_reply_draft() if enabled
        end
    end
    API-->>User: RunResponse
```

## 3. Life of one email in the scheduled sync

```mermaid
stateDiagram-v2
    [*] --> pending: discovered
    pending --> processing: claimed
    processing --> done: saved
    processing --> failed: error
    failed --> processing: retry after backoff
    processing --> needs_review: retries used up
    processing --> missing: deleted from mailbox
    done --> [*]
    needs_review --> [*]
    missing --> [*]
```
