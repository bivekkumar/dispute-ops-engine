# Dispute Extraction Engine

A multi-agent system that triages a dispute mailbox. For every email conversation a **supervisor
agent** decides what has to happen; an **extraction agent** turns dispute notices and their PDF
attachments into structured records; a **draft-reply agent** writes an answer for a human to review.

"Acme Finserv" is a fictional client. All account numbers, IFSC codes and addresses here are dummy values.

```mermaid
flowchart LR
    O[Outlook mailbox<br/>Microsoft Graph] --> S{Supervisor agent}
    S -->|extract| E[Extraction agent<br/>PDF text / vision / tools]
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
3. If it reports a dispute, the **extraction agent** pulls out the details (amount, transaction number, account and so on).
4. Ordinary code, not AI, checks those details against the client's rules.
5. If someone is waiting for an answer, the **reply agent** writes a draft. A person reviews and sends it.

**Diagrams:** [how data flows through the whole system](docs/WORKFLOW.md) ·
[one diagram for every Python file](docs/diagrams/README.md)

**Reading the code?** Start with the supervisor,
[agent.py](app/supervisor/agent.py) and its [tools](app/supervisor/tools.py), then
[extraction](app/extraction/graph.py) and [reply](app/reply/nodes.py).

## Agents

The **supervisor is an autonomous agent** ([agent.py](app/supervisor/agent.py)). It has the extraction and
reply agents as **tools**, and chooses which to call and in what order.

| Agent | Decides | Does not | Default model |
| --- | --- | --- | --- |
| **Supervisor** ([app/supervisor](app/supervisor)) | extract, reply, both or neither | extract values or write replies | `gpt-4o-mini` |
| **Extraction** ([app/extraction](app/extraction)) | whether a document must be read again with vision | keep or reject records | `gpt-4o` to extract, `gpt-4o-mini` as agent |
| **Draft reply** ([app/reply](app/reply)) | the wording of a draft | send mail, promise outcomes | `gpt-4o` |

Built from LangChain's `create_agent` for the supervisor, and a LangGraph graph for extraction (typed state
with reducers, `Send` to extract the parts of a long thread in parallel, `ToolNode` for re-reading a document).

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
- **The supervisor is limited:** four turns, one run of each agent, and safety rules it cannot override.
- **No drafts to automated senders** (`no-reply`, `mailer-daemon`, `postmaster`), checked in code.
- **Business rules are code, not model judgement.** Which records are valid is decided in
  [rules.py](app/extraction/rules.py).
- **The agent loop is limited:** three turns with tools, then it must finish.
- **LangSmith tracing is switched off** while a thread runs, because traces would carry unmasked email text.

Built with **LangGraph** and **LangChain**. Python 3.12+, FastAPI, SQLAlchemy (async) with Alembic, boto3 for S3-compatible storage, any
OpenAI-compatible model endpoint.

---

## 1. System overview

| Capability | What it does |
| --- | --- |
| **Outlook integration** | Microsoft Graph with the client-credentials flow (application permission `Mail.Read`; `Mail.ReadWrite` only to save drafts). Reads one mailbox folder, groups messages into conversations (threads) and downloads PDF attachments up to `MAX_ATTACHMENT_BYTES`. |
| **PDF text and scans** | Pages with a text layer are read directly. Scanned pages are rendered and transcribed by a vision model, at most `OCR_MAX_PAGES` per document. |
| **Unreadable pages** | Pages that cannot be read (over the limit, a bad answer, a password) are listed in `warnings` and mark the thread `needs_human_review`. They are never silently treated as blank. |
| **Structured extraction** | Strict-JSON-schema calls fill one record per dispute. Long threads are split into parts of about `EXTRACT_CHUNK_TOKENS`, sent `EXTRACT_CONCURRENCY` at a time. |
| **Acme validation rules** | Plain code normalises amounts, dates and layer, checks ownership (Acme accounts, IFSC, `ZACME` virtual accounts), derives fields, de-duplicates, and keeps or drops each record with a reason. |
| **Duplicate attachments** | Attachments in one conversation with identical bytes (same SHA-256) are read and extracted once, whatever their file names. Storage still keeps every copy. |
| **Supervisor routing** | Each conversation goes to the extraction agent, the draft-reply agent, both or neither. |
| **Draft replies** | A reply draft for human review, optionally saved to Outlook Drafts. Never sent. |
| **Agent escalation** | The straight path runs first. The tool-using agent runs only when no UTR was found (see §2.4). |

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
2. **Decide.** The supervisor reads the subject, message bodies and attachment names, and calls the agents it needs.
3. **Extract** (if picked). Identical attachments are collapsed and read, then the record form is filled.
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
| `extraction_results` | processed conversation | status, kept and dropped counts, model, cost |
| `stored_files` | object written to storage | key, kind, size, SHA-256, retention |
| `dispute_records` | kept dispute record | typed fields, every `*_raw` text, tenant extras, the tenant's output |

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
(`STORE_ATTACHMENTS=true`) through the S3 API.

Keys are built only from the tenant slug, a date, the app's own UUIDs and the file's SHA-256.
Every key is checked against a strict pattern before use, so a file name, subject, UTR or
account number cannot end up in a key:

```
<S3_PREFIX><tenant>/results/YYYY/MM/DD/<result_id>.json
<S3_PREFIX><tenant>/attachments/YYYY/MM/DD/<email_id>/<sha256>.pdf
```

- File names live only inside the private result JSON object.
- The object is written first, then its `stored_files` row in the same transaction that marks
  the email `done`. A row therefore always points at an object that exists.
- **Retention:** PDFs are deleted after `RETENTION_ATTACHMENT_DAYS` (90) and result JSON after
  `RETENTION_RESULT_DAYS` (180). The rows stay, marked `deleted_at`.
- **Encryption:** set server-side encryption with `S3_SSE` (`AES256` or `aws:kms`) in production.

### 2.4 When the tool-using agent runs

Only when the first extraction found **no UTR** and the thread has attachments. The agent may call
`read_with_vision` on a document whose text looks wrong; the records are then extracted again. It gets
three turns with the tool, then must finish. Otherwise the records from the first pass go straight to
the rules.

---

## 3. Execution modes

All modes read the **real mailbox** and send content to **OpenAI**. Run them only against a
mailbox and data you are approved to process.

### 3.1 On-demand: `POST /run`

Fetches the newest messages (grouped into conversations), processes them and returns the records in the response.
**It stores nothing:** no database, no object storage, and every call re-reads the mailbox from
scratch.

Optional request body (both fields default to the environment):

```json
{ "limit": 5, "lookback_days": 3 }
```

| Field | Range | Default from |
| --- | --- | --- |
| `limit` (newest messages, grouped into conversations) | 1–100 | `PAGE_LIMIT` |
| `lookback_days` | 1–365 | `LOOKBACK_DAYS` |

### 3.2 Scheduled sync

The sync processes each email **once**, with retries, and stores the results.

1. **Lock** the mail source. Runs never overlap, even across processes.
2. **Sweep** claims left by a crashed run and retry them.
3. **Discover** new message IDs newest first, from just below the checkpoint. Insert them as
   `pending`; duplicates are ignored. A long backlog resumes on the next run.
4. **Claim** whole threads, newest first, up to `SCHEDULE_EMAIL_LIMIT` emails. A thread is never
   split across runs.
5. **Process** each conversation with the same pipeline as `POST /run`. In one transaction,
   write the result row, the stored files and the kept records, and mark the emails `done`.
6. **Retry** failures after 15, 30 and 60 minutes (`SCHEDULE_RETRY_BACKOFF_MINUTES`). After the
   last retry, the email becomes `needs_review`.
7. **Retention** sweep of expired objects.

**CLI, one run then exit:**

```bash
python -m app.sync.service --once
```

It prints a JSON run report with the run status and the counts discovered, claimed, done and
failed. Without `--once`, the same command loops every `SCHEDULE_INTERVAL_MINUTES`.

**Timer inside the API:** set `SCHEDULER_ENABLED=true` and start the API. The loop starts with
the app and stops cleanly with it.

- If enabled but misconfigured, the app refuses to start and names the missing variables.
- With `SCHEDULER_ENABLED=false` (the default), only `POST /run` is active and no database or
  storage setting is read.

The first run starts from `SCHEDULE_FIRST_RUN_FROM`: `now` means no backfill, or give an ISO
date-time to backfill from.

---

## 4. Local setup and runbook

### 4.1 Prerequisites

- Python 3.12+ and Docker.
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
S3_ADDRESSING_STYLE=path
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

All settings come from the environment, or from `.env` (an exported variable wins).
`.env.example` lists every variable with comments. Never put real values in `.env.example`.

### Core: needed by every mode

| Variable | Purpose |
| --- | --- |
| `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` | Azure app registration (client credentials) |
| `OUTLOOK_MAILBOX`, `OUTLOOK_FOLDER` | Mailbox address and folder (default `Inbox`) |
| `LLM_BASE_URL`, `LLM_API_KEY` | OpenAI or a compatible endpoint |
| `EXTRACT_MODEL`, `VISION_MODEL` | Extraction and vision OCR (default `gpt-4o`) |
| `AGENT_MODEL` | The extraction agent's tool loop (default `gpt-4o-mini`) |
| `SUPERVISOR_MODEL`, `REPLY_MODEL` | Supervisor (default `gpt-4o-mini`) and draft-reply agent (`gpt-4o`) |
| `SAVE_DRAFTS_TO_OUTLOOK` | Also save drafts to Outlook (default `false`; needs `Mail.ReadWrite`) |
| `OCR_MAX_PAGES` | Scanned pages sent to vision per document (default 40; `0` = no cap). Text-layer pages are never capped. |
| `EXTRACT_CHUNK_TOKENS`, `EXTRACT_CONCURRENCY` | Size of each part of a long thread, and how many at once (defaults 8000, 3) |
| `PAGE_LIMIT`, `LOOKBACK_DAYS` | `POST /run` defaults: newest 25 messages (grouped into conversations), last 7 days |
| `MAX_ATTACHMENT_BYTES` | Largest attachment downloaded (default 5 MB) |

### Database: sync and `/sync/status`

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | `postgresql+asyncpg://user:pass@host:port/db` |
| `DB_SSL_MODE`, `DB_SSL_ROOT_CERT` | `disable` locally. `verify-full` plus the managed Postgres CA bundle in production. |

### Object storage: sync only

| Variable | Purpose |
| --- | --- |
| `S3_ENDPOINT_URL` | MinIO URL locally; empty for AWS S3 |
| `S3_REGION`, `S3_BUCKET`, `S3_PREFIX` | Bucket, and an optional key prefix |
| `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | Set both, or neither to use the server's IAM role |
| `S3_ADDRESSING_STYLE` | `path` for MinIO, `auto` for AWS |
| `S3_SSE`, `S3_KMS_KEY_ID` | Server-side encryption: empty, `AES256` or `aws:kms` |
| `STORE_ATTACHMENTS` | Also store PDFs (default `true`; the result JSON is always stored) |
| `RETENTION_ATTACHMENT_DAYS`, `RETENTION_RESULT_DAYS` | Days before stored objects are deleted (90, 180; `0` keeps them forever) |

### Scheduler

| Variable | Purpose |
| --- | --- |
| `SCHEDULER_ENABLED` | Start the timer inside the API (default `false`) |
| `SCHEDULE_INTERVAL_MINUTES` | Minutes between run starts (default 15) |
| `SCHEDULE_EMAIL_LIMIT` | Emails claimed per run, as whole threads (default 25) |
| `SCHEDULE_RETRY_BACKOFF_MINUTES` | Waits between retries (default `15,30,60`) |
| `SCHEDULE_LOCK_LEASE_MINUTES` | Run lock and claim lease, renewed while working (default 30) |
| `SCHEDULE_SCAN_OVERLAP_MINUTES` | How far each scan re-reads below the checkpoint, for late mail (default 60) |
| `SCHEDULE_SCAN_PAGE_SIZE`, `SCHEDULE_SCAN_MAX_PAGES` | Graph paging per run (defaults 50, 20) |
| `SCHEDULE_FIRST_RUN_FROM` | `now`, or an ISO date-time to backfill from |

---

## 7. Project layout

```
app/
  pipeline.py       hands one thread to the supervisor
  state.py          what travels through the graph
  main.py           HTTP routes
  config.py         settings
  supervisor/       agent, tools, state, prompts
  extraction/       graph, nodes, state, tools, pdf, schema, rules, prompts
  reply/            nodes, prompts
  shared/           llm, security, email, outlook, cleaners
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

The tests need no API key, mailbox or network. They cover routing, the tool loop, long threads, scanned pages, the
security gate, client rules, draft saving and how the sync calls the graph. They do not measure model accuracy, and do not exercise the Postgres or S3 paths.

## 9. Current limits

- The supervisor sees attachment **names**, not their contents.
- A conversation that already has an Outlook draft gets no second one, even after a new message.
  The new draft text is still in the result.
- The reply agent does not look at Sent Items, so it can draft for a thread someone already answered.
- Records are stored, not delivered to any downstream system.
- Cost is not tracked.
- A model answer cut off at the output limit fails the thread; lower `EXTRACT_CHUNK_TOKENS` if that happens.
- Attachment de-duplication needs identical bytes.
- Account matching is exact: spaces or hyphens in an account number cause a false `account_guard` drop.
- The Graph token is renewed only between sync runs.
