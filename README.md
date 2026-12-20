# Dispute Extraction Engine

A multi-agent system that triages a dispute mailbox. For every email conversation a **supervisor
agent** decides what has to happen; an **extraction agent** turns dispute notices and their PDF
attachments into structured records; a **draft-reply agent** writes an answer for a human to review.

"Acme Finserv" is a fictional client. All account numbers, IFSC codes and addresses here are dummy values.

```mermaid
flowchart LR
    O[Outlook mailbox<br/>Microsoft Graph] --> S{Supervisor agent}
    S -->|extract| E[Extraction agent<br/>PDF text / OCR / tools]
    S -->|reply| R[Draft-reply agent]
    S -->|neither| X[Skip]
    E --> T[Tenant rules<br/>deterministic]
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

**Reading the code?** Start in this order: [api.py](dispute/api.py) →
[supervisor.py](dispute/agents/supervisor.py) → [extraction.py](dispute/agents/extraction.py) →
[tenant.py](dispute/tenant.py) → [reply.py](dispute/agents/reply.py).

## Agents

| Agent | Decides | Does not | Default model |
| --- | --- | --- | --- |
| **Supervisor** ([supervisor.py](dispute/agents/supervisor.py)) | extract, reply, both or neither | extract values or write replies | `gpt-4o-mini` |
| **Extraction** ([extraction.py](dispute/agents/extraction.py)) | which documents to read, which OCR strategy, when to re-read | normalise, filter or keep records | `gpt-4o` to extract, `gpt-4o-mini` to coordinate |
| **Draft reply** ([reply.py](dispute/agents/reply.py)) | the wording of a draft | send mail, promise outcomes | `gpt-4o` |

### Guardrails

- **Security gate on every model call** ([security.py](dispute/security.py)): size and image-type limits,
  hidden characters removed, secrets (OTP, CVV, PIN, passwords, card numbers, API keys) deleted, personal
  data (email, phone, Aadhaar, PAN) replaced with placeholders and restored afterwards, and prompt-injection
  phrases flagged. A flagged thread is extracted, marked `needs_human_review` and gets no draft.
  These are pattern rules: they miss things. Names, addresses, account numbers and UTRs are sent as they are,
  and pictures of scanned pages cannot be checked before sending.
- **Nothing is sent.** Drafts are returned in the result and, only if `SAVE_DRAFTS_TO_OUTLOOK=true`,
  saved to the Drafts folder.
- **Email content is treated as untrusted:** the supervisor and reply prompts say never to follow
  instructions inside it. This lowers the prompt-injection risk but does not remove it, so review every draft.
- **A missed dispute costs most:** an unusable supervisor answer falls back to extraction only, and never drafts.
- **No drafts to automated senders** (`no-reply`, `mailer-daemon`, `postmaster`), checked in code.
- **Business rules are code, not model judgement.** Which records are valid is decided in
  [tenant.py](dispute/tenant.py).
- **The agent loop is budgeted** (iterations, tool calls, wall clock).

Python 3.12+, FastAPI, SQLAlchemy (async) with Alembic, boto3 for S3-compatible storage, any
OpenAI-compatible model endpoint.

---

## 1. System overview

| Capability | What it does |
| --- | --- |
| **Outlook integration** | Microsoft Graph with the client-credentials flow (application permission `Mail.Read`; `Mail.ReadWrite` only to save drafts). Reads one mailbox folder, groups messages into conversations (threads) and downloads PDF attachments up to `MAX_ATTACHMENT_BYTES`. |
| **PDF text and OCR** | A configurable chain (`OCR_CHAIN`, default `native_pdf,vision_llm`). Pages with a text layer are read directly. Scanned pages are rendered and transcribed by a vision model. |
| **Mixed PDFs** | A PDF that mixes text and scanned pages has its text pages read directly and its scanned pages sent to vision. At most `OCR_MAX_PAGES` scanned pages per document; the pages left out are reported. |
| **Unreadable pages** | A scanned page the vision model refuses, or answers badly, is tried twice. It is then logged and reported as *not transcribed*, never silently treated as blank. The conversation goes to the agent, which can re-read it. |
| **OpenAI extraction** | One strict-JSON-schema call fills a standard 20-field dispute record per dispute. Large threads (over `EXTRACT_MAX_INPUT_TOKENS`, or an answer cut off at the output limit) are extracted in parts of about `EXTRACT_CHUNK_TOKENS`, `EXTRACT_CONCURRENCY` at a time, and the results merged. |
| **Acme validation rules** | The tenant layer normalises amounts, dates and layer, checks ownership (Acme accounts, IFSC, `ZACME` virtual accounts), derives fields, de-duplicates, and keeps or drops each record with a reason. |
| **Duplicate attachments** | Attachments in one conversation with identical bytes (same SHA-256) are read and extracted once, whatever their file names. Storage still keeps every copy. |
| **Supervisor routing** | Each conversation goes to the extraction agent, the draft-reply agent, both or neither. |
| **Draft replies** | A reply draft for human review, optionally saved to Outlook Drafts. Never sent. |
| **Agent escalation** | The deterministic path runs first. A model-driven loop runs only for hard cases (see §2.4). |

### The dispute record

Every tenant gets the same **20 fields**:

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

Each tenant is a Python class in `tenant.py` with five hooks, run in this order:

```
normalize → validate → derive → dedupe_key → to_output
```

The order matters: Acme's account guard reads `bank_account_number` before `derive` moves a
virtual account out of that field.

---

## 2. Architecture and data flow

### 2.1 Pipeline (shared by both execution modes)

1. **Fetch.** Graph returns the conversation and its PDF attachments.
2. **Route.** The supervisor reads the subject, message bodies and attachment names, and picks the agents.
3. **Extract** (if picked). Identical attachments are collapsed, read through the OCR chain, and the
   20-field record is filled. Hard cases escalate to the agent loop (§2.4).
4. **Tenant rules.** Acme keeps or drops each record, with a reason.
5. **Draft a reply** (if picked), with the kept records as context. It is skipped when extraction failed,
   so the whole conversation is retried together.
6. **Output.** `POST /run` returns JSON. The scheduled sync writes to Postgres and object storage.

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

### 2.4 When the agent loop runs

Every conversation takes the deterministic path first. The agent loop runs only when that
wasn't enough:

| Escalates when | Why |
| --- | --- |
| OCR fell back or failed | The text may be unusable in a way a fixed threshold can't detect |
| Some scanned pages were not transcribed | The agent can re-read just those pages |
| A document is over the page cap | Worth choosing which pages matter |
| More than 6 distinct documents | Reading all of them blind is wasteful |
| Extraction returned nothing | Worth one more attempt after re-reading |

The loop can re-read a document with another OCR strategy or another page window, and
re-extract.

- **Budget:** 8 iterations, 16 tool calls, 180 seconds. A $0.50 cap is also set, but it only
  applies when the endpoint reports cost, and OpenAI's does not.
- **Fallback:** the deterministic records are kept, so the loop can improve on them but never
  do worse.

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
python -m dispute.sync --once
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
uvicorn dispute.api:app --reload
```

Open **http://127.0.0.1:8000/docs**. Check the setup in this order:

1. `GET /health`
2. `GET /outlook/ping`
3. `GET /sync/status`

Only then use `POST /run` or the sync.

### 4.6 Run the sync

```bash
python -m dispute.sync --once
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
| `GET /health` | environment only | `ok`, the missing settings, the mailbox, tenant and OCR chain. Start here. |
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

- `mailbox`, `conversations_seen`, `records_total` and `cost_usd`;
- per conversation: `routing`, `draft_reply`, `draft_status`, `status` (`completed`, `empty` or `failed`), kept `records`, `dropped`
  records with reasons, `orchestrator_status` and `model_id`.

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
| `REPAIR_MODEL`, `ORCHESTRATOR_MODEL` | JSON repair and the agent loop (default `gpt-4o-mini`) |
| `SUPERVISOR_MODEL`, `REPLY_MODEL` | Supervisor (default `gpt-4o-mini`) and draft-reply agent (`gpt-4o`) |
| `SAVE_DRAFTS_TO_OUTLOOK` | Also save drafts to Outlook (default `false`; needs `Mail.ReadWrite`) |
| `OCR_CHAIN` | Strategies in order: `native_pdf`, `tesseract` (needs the `tesseract` binary installed), `vision_llm`. Remove `vision_llm` to guarantee no page goes to a vision model. |
| `OCR_MAX_PAGES` | Scanned pages rendered per document read (default 40; `0` = no cap). Text-layer pages are never capped. |
| `EXTRACT_MAX_INPUT_TOKENS`, `EXTRACT_CHUNK_TOKENS`, `EXTRACT_CONCURRENCY` | When and how to extract in parts (defaults 100000, 8000, 3) |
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
dispute/
  agents/
    supervisor.py   routes each conversation
    extraction.py   deterministic path plus the budgeted tool-using loop
    reply.py        drafts replies
  api.py            HTTP routes and the pipeline that connects the agents
  tools.py          the extraction agent's tools: read a document, extract records
  extract.py        extraction prompts, in one call or in parts
  ocr.py            text layer, Tesseract and vision OCR
  llm.py            model gateway
  models.py         the 20-field dispute record
  tenant.py         TenantWrapper and Acme's rules: the only client-specific code
  toolkit.py        parsing and matching helpers
  outlook.py        Microsoft Graph: auth, paging, attachments, drafts
  sync.py           scheduled sync: lock, claim, process, retry, retention
  tables.py, db.py, storage.py, config.py
migrations/         Alembic revisions
tests/              offline tests (scripted fake model, synthetic data)
```

## 8. Tests

```bash
pip install -r requirements-dev.txt
ruff check .
pytest
```

The tests need no API key, mailbox or network. They cover routing, draft saving, tenant rules and how
the sync calls the pipeline. They do not measure model accuracy, and do not exercise the Postgres or S3 paths.

## 9. Current limits

- The supervisor sees attachment **names**, not their contents.
- A conversation that already has an Outlook draft gets no second one, even after a new message.
  The new draft text is still in the result.
- The reply agent does not look at Sent Items, so it can draft for a thread someone already answered.
- Records are stored, not delivered to any downstream system.
- Cost is not tracked: `cost_usd` is 0 when the endpoint reports none.
- Attachment de-duplication needs identical bytes.
- Account matching is exact: spaces or hyphens in an account number cause a false `account_guard` drop.
- The Graph token is renewed only between sync runs.
