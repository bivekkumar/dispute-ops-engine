# Dispute Extraction Engine

An AI system that triages a dispute mailbox. For every email conversation a **supervisor agent**
decides what has to happen and calls its tools: **parse documents** turns PDF attachments into text,
**extraction** turns dispute notices into structured records, and **draft reply** writes an answer for
a person to review.

"Acme Finserv" is a fictional client. All account numbers, IFSC codes and addresses here are dummy values.

```mermaid
flowchart LR
    O[Outlook mailbox<br/>Microsoft Graph] --> S{Supervisor agent}
    S -->|parse| P[Document parsing<br/>PDF text / Tesseract / vision]
    P --> S
    S -->|extract| E[Extraction]
    S -->|reply| R[Draft-reply agent]
    S -->|neither| X[Skip]
    E --> T[Client rules<br/>plain code]
    T --> J[JSON / Postgres + S3]
    T -. kept records .-> R
    R --> D[Draft for human review<br/>never sent]
```

## In plain words

1. An email arrives in the dispute mailbox.
2. The **supervisor** reads it and decides what is needed.
3. If it reports a dispute, **extraction** pulls out the details (amount, transaction number, account and so on).
4. Ordinary code, not AI, checks those details against the client's rules.
5. If someone is waiting for an answer, the **reply agent** writes a draft. A person reviews and sends it.

**Diagrams:** [how data flows through the whole system](docs/WORKFLOW.md) ·
[one diagram for every Python file](docs/diagrams/README.md)

**Reading the code?** Start with the supervisor,
[agent.py](app/supervisor/agent.py) and its [tools](app/supervisor/tools.py), then
[parsing](app/parsing/documents.py), [extraction](app/extraction/graph.py) and [reply](app/reply/agent.py).

## The supervisor and its tools

The **supervisor is an autonomous agent** ([agent.py](app/supervisor/agent.py)). Parsing, extraction and the
draft reply are its **tools** ([tools.py](app/supervisor/tools.py)); it chooses which to call and in what order.
No tool is an agent: each runs fixed steps.

| Part | Decides | Does not | Model |
| --- | --- | --- | --- |
| **Supervisor** ([app/supervisor](app/supervisor)) | which tools to use | extract values or write replies | `gpt-4o-mini` |
| **Document parsing** ([app/parsing](app/parsing)) | nothing: text layer, then Tesseract, then vision | know anything about disputes | `gpt-4o`, only for pages it must see |
| **Extraction** ([app/extraction](app/extraction)) | nothing: fixed steps | open files, keep or reject records (rules do) | `gpt-6-sol` |
| **Draft reply** ([app/reply](app/reply)) | the wording of a draft | send mail, promise outcomes | `gpt-4o` |

Built from LangChain's `create_agent` for the supervisor, and a LangGraph graph for extraction (typed state;
the parts of a long thread are extracted side by side).

### Guardrails

- **Security gate on every model call** ([security.py](app/shared/security.py)): size and image-type limits,
  hidden characters removed, secrets (OTP, CVV, PIN, passwords, card numbers, API keys) deleted, personal
  data (email, phone, Aadhaar, PAN) replaced with placeholders and restored afterwards, and prompt-injection
  phrases flagged. A flagged thread is extracted, marked `needs_human_review` and gets no draft.
  These are pattern rules: they miss things. Names, addresses, account numbers and UTRs are sent as they are,
  and pictures of scanned pages cannot be checked before sending.
- **Nothing is sent.** Drafts are returned in the result and, only if `SAVE_DRAFTS_TO_OUTLOOK=true`,
  saved to the Drafts folder.
- **Email content is treated as untrusted:** the supervisor and reply prompts say never to follow
  instructions inside it. This lowers the prompt-injection risk but does not remove it, so review every draft.
- **A missed dispute costs most:** suspicious text, or an unusable supervisor answer, is always extracted.
- **The supervisor is limited:** four turns, one run of each tool, and safety rules it cannot override.
- **No drafts to automated senders** (`no-reply`, `mailer-daemon`, `postmaster`), checked in code.
- **Business rules are code, not model judgement.** Which records are valid is decided in
  [rules.py](app/extraction/rules.py).
- **The agent loop is limited:** five supervisor turns at most.
- **LangSmith tracing is switched off** while a thread runs, because traces would carry unmasked email text.

Built with **LangGraph** and **LangChain**. Python 3.12+, FastAPI, SQLAlchemy (async) with Alembic, boto3 for S3-compatible storage, any
OpenAI-compatible model endpoint.

---

## 1. System overview

| Capability | What it does |
| --- | --- |
| **Outlook integration** | Microsoft Graph with the client-credentials flow (application permission `Mail.Read`; `Mail.ReadWrite` only to save drafts). Reads one mailbox folder, groups messages into conversations (threads) and downloads PDF attachments up to 5 MB. |
| **PDF text and scans** | Cheapest way first: the PDF's text layer; for a scanned page, Tesseract on this computer; if its average confidence is below 70, the vision model. At most 40 scanned pages per document. |
| **Unreadable pages** | Pages that cannot be read (over the limit, a bad answer, a password) are listed in `warnings` and mark the thread `needs_human_review`. They are never silently treated as blank. |
| **Structured extraction** | Strict-JSON-schema calls fill one record per dispute. Long threads are split into parts of about 8,000 tokens, three at a time. |
| **Acme validation rules** | Plain code normalises amounts, dates and layer, checks ownership (Acme accounts, IFSC, `ZACME` virtual accounts), derives fields, de-duplicates, and keeps or drops each record with a reason. |
| **Duplicate attachments** | Attachments in one conversation with identical bytes (same SHA-256) are read and extracted once, whatever their file names. Storage still keeps every copy. |
| **Overlapping threads** | The next thread is parsed while the extractor works on the previous one ([details](docs/WORKFLOW.md#4-how-threads-overlap)). |
| **Supervisor routing** | Each conversation goes to extraction, the draft reply, both or neither. |
| **Draft replies** | A reply draft for human review, optionally saved to Outlook Drafts. Never sent. |
| **Vision fallback** | If the first pass finds no UTR, every document is read again as pictures and extracted once more (see §2.4). |

### The dispute record

Each record has **20 standard fields** and 3 extra ones for this client. The standard ones include:

- UTR, FIR and complaint numbers;
- complainant and police-station city and state;
- officer contact details;
- bank account and IFSC;
- transaction and dispute amounts;
- dates, layer and dispute reason.

Every field is nullable. Amounts, dates and layer come back as a pair:

- `raw` is the text exactly as written;
- `value` is the parsed value.

Keeping `raw` means a misparse can always be recomputed.

The client's rules are plain functions in [rules.py](app/extraction/rules.py):

```
clean → why_drop → add_fixed_values → rename to the client's field names
```

---

## 2. Architecture and data flow

### 2.1 Pipeline (shared by both execution modes)

1. **Fetch.** Graph returns the conversation and its PDF attachments.
2. **Decide.** The supervisor reads the subject, message bodies and attachment names, and calls the tools it needs.
3. **Parse, then extract** (if picked). Identical attachments are collapsed and turned into text; then the record form is filled.
4. **Client rules.** Each record is kept or dropped, with a reason.
5. **Draft a reply** (if picked), with the kept records as context.
6. **Output.** `POST /run` returns JSON. The scheduled sync writes to Postgres and object storage.

A thread that fails part-way returns `failed` and is retried as a whole by the sync.

### 2.2 PostgreSQL: the `dispute` schema

The scheduled sync keeps its state in its own schema, **`dispute`**, created and versioned only by
Alembic (`migrations/`). Other schemas are never read or written. Alembic autogenerate is filtered
to `dispute`, so it cannot propose changes elsewhere.

| Table | One row per | Holds |
| --- | --- | --- |
| `mail_sources` | mailbox folder the scheduler reads | tenant, mailbox, folder, enabled |
| `sync_state` | mail source | run lock (a lease) and the scan checkpoint |
| `sync_runs` | scheduler run | trigger, status, timings, counts, error kind |
| `emails` | Outlook message (immutable Graph ID) | status, attempt count, next retry, claim lease |
| `email_attempts` | processing attempt of one email | outcome and error kind |
| `extraction_results` | processed conversation | status, kept and dropped counts |
| `stored_files` | object written to storage | key, kind, size, SHA-256, retention |
| `dispute_records` | kept dispute record | typed fields, every `*_raw` text, client extras, the record in the client's field names |

**Email statuses:**

| Status | Meaning |
| --- | --- |
| `pending` | Seen, not yet processed |
| `processing` | Claimed by a run |
| `done` | Processed and stored |
| `failed` | Waiting for a retry |
| `needs_review` | Failed after the last retry |
| `missing` | Deleted from the mailbox before processing |

**Privacy:** the tracking tables hold only IDs, times, statuses, counts and error *kinds*
(an exception class name), never mail content. `dispute_records` is the deliberate exception: it
holds the extracted disputes themselves.

### 2.3 Object storage: MinIO locally, S3 in production

The sync stores each conversation's **result JSON** (always) and its **PDF attachments**
through the S3 API.

Keys are built only from the tenant slug, a date, the app's own UUIDs and the file's SHA-256.
Every key is checked against a strict pattern before use, so a file name, subject, UTR or
account number cannot end up in a key:

```
<client>/results/YYYY/MM/DD/<result_id>.json
<client>/attachments/YYYY/MM/DD/<email_id>/<sha256>.pdf
```

- File names live only inside the private result JSON object.
- The object is written first, then its `stored_files` row in the same transaction that marks
  the email `done`. A row therefore always points at an object that exists.
- **Retention:** PDFs are deleted after 90 days and result JSON after 180. The rows stay, marked
  `deleted_at`.
- **Encryption:** set the bucket's default encryption. AWS S3 encrypts new objects by default; use
  a KMS key there if your policy requires one.

### 2.4 The vision fallback

Only when the first extraction found **no UTR** and the thread has attachments: every document is read
again page by page as pictures, in case its text layer was wrong, and the thread is extracted once more.
The new records replace the old. If vision gives no new text, the first records go to the rules. The
fallback runs at most once.

---

## 3. Execution modes

All modes read the **real mailbox** and send content to **OpenAI**. Run them only against a
mailbox and data you are approved to process.

### 3.1 On-demand: `POST /run`

Fetches the newest messages (grouped into conversations), processes them and returns the records in the response.
**It stores nothing:** no database, no object storage, and every call re-reads the mailbox from
scratch.

Optional request body:

```json
{ "limit": 5, "lookback_days": 3 }
```

| Field | Range | Default |
| --- | --- | --- |
| `limit` (newest messages, grouped into conversations) | 1–100 | 25 |
| `lookback_days` | 1–365 | 7 |

### 3.2 Scheduled sync

The sync processes each email **once**, with retries, and stores the results.

1. **Lock** the mail source. Runs never overlap, even across processes.
2. **Sweep** claims left by a crashed run and retry them.
3. **Discover** new message IDs newest first, from just below the checkpoint. Insert them as
   `pending`; duplicates are ignored. A long backlog resumes on the next run.
4. **Claim** whole threads, newest first, up to 25 emails. A thread is never
   split across runs.
5. **Process** the conversations with the same pipeline as `POST /run`, up to three at a time. For each, in one transaction,
   write the result row, the stored files and the kept records, and mark the emails `done`.
6. **Retry** failures after 15, 30 and 60 minutes. After the
   last retry, the email becomes `needs_review`.
7. **Retention** sweep of expired objects.

**CLI, one run then exit:**

```bash
python -m app.sync.service --once
```

It prints a JSON run report with the run status and the counts discovered, claimed, done and
failed. Without `--once`, the same command runs every 15 minutes.

**Timer inside the API:** set `SCHEDULER_ENABLED=true` and start the API. The loop starts with
the app and stops cleanly with it.

- If enabled but misconfigured, the app refuses to start and names the missing variables.
- With `SCHEDULER_ENABLED=false` (the default), only `POST /run` is active and no database or
  storage setting is read.

The first run starts from when the mailbox was first added: older mail is not processed.

---

## 4. Local setup and runbook

### 4.1 Prerequisites

- Python 3.12+ and Docker.
- [Tesseract OCR](https://tesseract-ocr.github.io/tessdoc/Installation.html), on the `PATH`. Optional:
  without it every scanned page goes to the vision model. It reads English by default.
- An Azure AD app registration with the **application** permission `Mail.Read`, admin-consented.
  No user signs in. If `/outlook/ping` returns 403, check this first.
- An OpenAI API key (or any OpenAI-compatible endpoint).

### 4.2 Install

```bash
python -m venv .venv
source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env` (see §6). It is git-ignored; never commit it.

### 4.3 Start local Postgres and MinIO

```bash
docker compose -f docker-compose.dev.yml up -d
docker compose -f docker-compose.dev.yml ps
```

| Service | Address | Notes |
| --- | --- | --- |
| PostgreSQL 18 | `127.0.0.1:5433`, database `dispute_dev` | Local development only |
| MinIO API | `http://127.0.0.1:9000` | S3-compatible |
| MinIO console | `http://127.0.0.1:9001` | Web UI |

Both listen on localhost only. Their credentials are throwaway local values, listed at the top
of `docker-compose.dev.yml`. Never point this setup at managed Postgres or production storage.

To stop:

```bash
docker compose -f docker-compose.dev.yml down
```

- `down` keeps the data.
- `down -v` **deletes** all local data.

**Create the bucket once.** In the MinIO console, create a bucket named as in `S3_BUCKET`
(locally `dispute-dev`). The app never creates buckets: the sync stops with
`bucket ... does not exist` if it is missing.

Local storage settings in `.env`:

```
S3_ENDPOINT_URL=http://127.0.0.1:9000
S3_BUCKET=dispute-dev
```

Also set `S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY` to the local MinIO credentials.

### 4.4 Run the database migrations

Set `DATABASE_URL` to the local value from `docker-compose.dev.yml`, then:

```bash
alembic upgrade head
alembic current
```

This creates the `dispute` schema and its tables. Other schemas are not touched.

To get SQL for a DBA to review, without connecting to any database:

```bash
alembic upgrade head --sql > dispute_schema_upgrade.sql
```

Production rules are in [migrations/README.md](migrations/README.md).

### 4.5 Run the API

```bash
uvicorn app.main:app --reload
```

Open **http://127.0.0.1:8000/docs**. Check the setup in this order:

1. `GET /health`
2. `GET /outlook/ping`
3. `GET /sync/status`

Only then use `POST /run` or the sync.

### 4.6 Run the sync

```bash
python -m app.sync.service --once
```

If the machine sleeps mid-run, the Graph token
can expire and the remaining emails fail with `fetch:OutlookError`; they are retried on the next
run.

Then check progress:

```bash
curl -s http://127.0.0.1:8000/sync/status
```

For an unattended timer, set `SCHEDULER_ENABLED=true` and start the API as in §4.5.

---

## 5. API endpoints

| Endpoint | Reads | What it returns |
| --- | --- | --- |
| `GET /health` | environment only | `ok`, the missing settings, the mailbox and client. Start here. |
| `GET /outlook/ping` | Graph (no mail content) | Proves the Azure credentials and mailbox work. `400` with the Graph error otherwise. |
| `GET /sync/status` | Postgres only (read-only) | Scheduler settings, plus one entry per mail source (see below). Works whether or not the scheduler is on. `503` if `DATABASE_URL` is unset or the database is down. |
| `POST /run` | mailbox + OpenAI | Processes the newest conversations and returns the records (see below). |
| `GET /docs` | — | Swagger UI, generated by FastAPI. `GET /openapi.json` gives the raw schema. |

`GET /sync/status` reports, per mail source:

- email counts by status;
- the backlog: due now, oldest due, runs needed to clear it, waiting retries, next retry time,
  expired claims, and whether an older scan is incomplete;
- the number of kept `dispute_records`;
- the run lock;
- the checkpoint and last success time;
- an `overdue` flag (no successful run for two intervals);
- the last run's status, duration, counts and error kind.

`POST /run` returns:

- `mailbox`, `conversations_seen` and `records_total`;
- per conversation: `routing`, `draft_reply`, `draft_status`, `status` (`completed`, `empty` or `failed`), kept `records`, `dropped`
  records with reasons, `warnings`, `security` and `error`.

---

## 6. Configuration

Only what differs between installations comes from the environment, or from `.env` (an exported
variable wins). `.env.example` lists every variable. Never put real values in `.env.example`.

Fixed values are constants in the code, next to where they are used: the model of each agent, the
limits on pages and attachments, the size of the parts of a long thread, and the sync's timings
(in `SchedulerSettings`, [config.py](app/config.py)).

| Variable | Purpose |
| --- | --- |
| `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` | Azure app registration (client credentials) |
| `OUTLOOK_MAILBOX`, `OUTLOOK_FOLDER` | Mailbox address and folder (default `Inbox`) |
| `LLM_BASE_URL`, `LLM_API_KEY` | OpenAI or a compatible endpoint |
| `SAVE_DRAFTS_TO_OUTLOOK` | Also save drafts to Outlook (default `false`; needs `Mail.ReadWrite`) |
| `SCHEDULER_ENABLED` | Start the sync timer inside the API (default `false`) |
| `DATABASE_URL` | Sync only: `postgresql+asyncpg://user:pass@host:port/db` |
| `DB_SSL_MODE`, `DB_SSL_ROOT_CERT` | Sync only: `disable` locally; `verify-full` plus the managed Postgres CA bundle in production |
| `S3_ENDPOINT_URL` | Sync only: MinIO URL locally; empty for AWS S3 |
| `S3_REGION`, `S3_BUCKET` | Sync only: where files are stored |
| `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | Sync only: set both, or neither to use the server's IAM role |

| Model | Used by |
| --- | --- |
| `gpt-4o-mini` | supervisor |
| `gpt-6-sol` | extraction |
| `gpt-4o` | document parsing (scanned pages), reply |

---

## 7. Project layout

```
app/
  pipeline.py       hands one thread to the supervisor
  main.py           HTTP routes
  config.py         settings
  supervisor/       agent, tools, state, prompts
  parsing/          documents, pdf, tesseract, prompts
  extraction/       graph, nodes, state, schema, rules, prompts
  reply/            agent, prompts
  shared/           llm, security, stages, email, outlook, cleaners
  sync/             scheduled sync: service, tables, db, storage
migrations/         Alembic revisions
tests/              offline tests (fake model, synthetic data)
```

## 8. Tests

```bash
pip install -r requirements-dev.txt
ruff check .
pytest
```

The tests need no API key, mailbox or network. They cover routing, the vision fallback, long threads, scanned pages, the
security gate, client rules, draft saving and how the sync calls the graph. They do not measure model accuracy, and do not exercise the Postgres or S3 paths.

## 9. Current limits

- The supervisor sees attachment **names**, not their contents.
- A conversation that already has an Outlook draft gets no second one, even after a new message.
  The new draft text is still in the result.
- The reply agent does not look at Sent Items, so it can draft for a thread someone already answered.
- Records are stored, not delivered to any downstream system.
- Cost is not tracked.
- A model answer cut off at the output limit fails the thread; lower `PART_TOKENS` in [nodes.py](app/extraction/nodes.py) if that happens.
- Attachment de-duplication needs identical bytes.
- Account matching is exact: spaces or hyphens in an account number cause a false `account_guard` drop.
- The Graph token is renewed only between sync runs.
