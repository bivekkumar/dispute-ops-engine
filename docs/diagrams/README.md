# Diagrams, one per Python file

Start with the [end-to-end workflow](../WORKFLOW.md).

| File | What it does |
| --- | --- |
| [app/__init__.py](app/__init__.md) | The top package. |
| [app/config.py](app/config.md) | Reads settings from the environment. |
| [app/extraction/__init__.py](app/extraction/__init__.md) | The extraction folder. |
| [app/extraction/graph.py](app/extraction/graph.md) | Extraction as a graph. The steps are fixed. |
| [app/extraction/nodes.py](app/extraction/nodes.md) | The steps of extraction. |
| [app/extraction/prompts.py](app/extraction/prompts.md) | What the extraction model is told. |
| [app/extraction/rules.py](app/extraction/rules.md) | The client's rules. Plain code, no AI. |
| [app/extraction/schema.py](app/extraction/schema.md) | The form the model fills in. |
| [app/extraction/state.py](app/extraction/state.md) | What travels through the extraction graph. |
| [app/main.py](app/main.md) | The web API. |
| [app/parsing/__init__.py](app/parsing/__init__.md) | The document parsing folder. |
| [app/parsing/documents.py](app/parsing/documents.md) | Parses every attachment of a thread into text. |
| [app/parsing/pdf.py](app/parsing/pdf.md) | Text out of PDFs: text layer, then Tesseract, then vision. |
| [app/parsing/prompts.py](app/parsing/prompts.md) | What the vision model is told. |
| [app/parsing/tesseract.py](app/parsing/tesseract.md) | Reads a page picture with Tesseract. |
| [app/pipeline.py](app/pipeline.md) | Hands email threads to the supervisor and collects the results. |
| [app/reply/__init__.py](app/reply/__init__.md) | The reply agent's folder. |
| [app/reply/agent.py](app/reply/agent.md) | The reply agent: writes a draft, and saves it if switched on. Nothing is sent. |
| [app/reply/prompts.py](app/reply/prompts.md) | What the reply agent is told, and its signature. |
| [app/shared/__init__.py](app/shared/__init__.md) | Code used by more than one agent. |
| [app/shared/cleaners.py](app/shared/cleaners.md) | Small helpers that tidy values. Plain code. |
| [app/shared/email.py](app/shared/email.md) | The shape of an email thread. |
| [app/shared/llm.py](app/shared/llm.md) | The only file that creates an AI model. |
| [app/shared/outlook.py](app/shared/outlook.md) | Reads mail and saves drafts through Microsoft Graph. |
| [app/shared/security.py](app/shared/security.md) | Checks everything sent to the AI model. |
| [app/shared/stages.py](app/shared/stages.md) | Lets parsing and the extractor work on different threads at once. |
| [app/supervisor/__init__.py](app/supervisor/__init__.md) | The supervisor agent's folder. |
| [app/supervisor/agent.py](app/supervisor/agent.md) | The autonomous supervisor and its safety rules. |
| [app/supervisor/prompts.py](app/supervisor/prompts.md) | What the supervisor is told. |
| [app/supervisor/state.py](app/supervisor/state.md) | The supervisor's notebook. |
| [app/supervisor/tools.py](app/supervisor/tools.md) | The supervisor's three tools: parse, extract, reply. |
| [app/sync/__init__.py](app/sync/__init__.md) | The scheduled sync's folder. |
| [app/sync/db.py](app/sync/db.md) | Creates the database connection. |
| [app/sync/service.py](app/sync/service.md) | The scheduled run, step by step. |
| [app/sync/storage.py](app/sync/storage.md) | Stores files and notes them in the database. |
| [app/sync/tables.py](app/sync/tables.md) | The database tables and how they link. |
| [migrations/env.py](migrations/env.md) | How Alembic connects and applies changes. |
| [migrations/versions/0001_email_tracking.py](migrations/versions/0001_email_tracking.md) | The first database version. |
| [migrations/versions/0002_dispute_records.py](migrations/versions/0002_dispute_records.md) | The second database version. |
| [migrations/versions/0003_drop_unused_result_columns.py](migrations/versions/0003_drop_unused_result_columns.md) | The third database version. |
| [tests/conftest.py](tests/conftest.md) | Shared fakes for the tests. |
| [tests/test_outlook_drafts.py](tests/test_outlook_drafts.md) | Checks draft saving against a fake server. |
| [tests/test_parsing.py](tests/test_parsing.md) | Checks the order: Tesseract first, then vision. |
| [tests/test_pipeline.py](tests/test_pipeline.md) | Checks the whole flow: the supervisor's choices, extraction, drafts. |
| [tests/test_real_client.py](tests/test_real_client.md) | One run with the real LangChain model against a fake server. |
| [tests/test_rules.py](tests/test_rules.md) | Checks the client rules. |
| [tests/test_security.py](tests/test_security.md) | Checks the security gate. |
| [tests/test_sync_wiring.py](tests/test_sync_wiring.md) | Checks that the sync gives the mailbox to the pipeline. |
