# Diagrams, one per Python file

Start with the [end-to-end workflow](../WORKFLOW.md).

| File | What it does |
| --- | --- |
| [app/__init__.py](app/__init__.md) | The top package. |
| [app/shared/__init__.py](app/shared/__init__.md) | Code used by more than one agent. |
| [app/supervisor/__init__.py](app/supervisor/__init__.md) | The supervisor agent's folder. |
| [app/extraction/__init__.py](app/extraction/__init__.md) | The extraction agent's folder. |
| [app/reply/__init__.py](app/reply/__init__.md) | The reply agent's folder. |
| [app/sync/__init__.py](app/sync/__init__.md) | The scheduled sync's folder. |
| [app/graph.py](app/graph.md) | The whole system: the three agents joined into one graph. |
| [app/state.py](app/state.md) | The shared notebook that travels through the graph. |
| [app/main.py](app/main.md) | The web API. |
| [app/config.py](app/config.md) | Reads settings from the environment. |
| [app/shared/llm.py](app/shared/llm.md) | The only file that creates an AI model. |
| [app/shared/security.py](app/shared/security.md) | Checks everything sent to the AI model. |
| [app/shared/email.py](app/shared/email.md) | The shape of an email thread. |
| [app/shared/outlook.py](app/shared/outlook.md) | Reads mail and saves drafts through Microsoft Graph. |
| [app/shared/cleaners.py](app/shared/cleaners.md) | Small helpers that tidy values. Plain code. |
| [app/supervisor/prompts.py](app/supervisor/prompts.md) | What the supervisor is told. |
| [app/supervisor/nodes.py](app/supervisor/nodes.md) | The supervisor decides who works on a thread. |
| [app/supervisor/graph.py](app/supervisor/graph.md) | The supervisor as a graph. |
| [app/extraction/graph.py](app/extraction/graph.md) | The extraction agent as a graph. |
| [app/extraction/nodes.py](app/extraction/nodes.md) | The steps of the extraction agent. |
| [app/extraction/state.py](app/extraction/state.md) | The extraction agent's notebook. |
| [app/extraction/schema.py](app/extraction/schema.md) | The form the model fills in. |
| [app/extraction/prompts.py](app/extraction/prompts.md) | What the extraction agent is told. |
| [app/extraction/pdf.py](app/extraction/pdf.md) | Text out of PDFs, with vision for scans. |
| [app/extraction/tools.py](app/extraction/tools.md) | The tool the extraction agent can call. |
| [app/extraction/rules.py](app/extraction/rules.md) | The client's rules. Plain code, no AI. |
| [app/reply/graph.py](app/reply/graph.md) | The reply agent as a graph. |
| [app/reply/nodes.py](app/reply/nodes.md) | Write the draft, then optionally save it. Nothing is sent. |
| [app/reply/prompts.py](app/reply/prompts.md) | What the reply agent is told, and its signature. |
| [app/sync/service.py](app/sync/service.md) | The scheduled run, step by step. |
| [app/sync/storage.py](app/sync/storage.md) | Stores files and notes them in the database. |
| [app/sync/tables.py](app/sync/tables.md) | The database tables and how they link. |
| [app/sync/db.py](app/sync/db.md) | Creates the database connection. |
| [migrations/env.py](migrations/env.md) | How Alembic connects and applies changes. |
| [tests/conftest.py](tests/conftest.md) | Shared fakes for the tests. |
| [tests/test_graph.py](tests/test_graph.md) | Checks the whole workflow. |
| [tests/test_rules.py](tests/test_rules.md) | Checks the client rules. |
| [tests/test_security.py](tests/test_security.md) | Checks the security gate. |
| [tests/test_real_client.py](tests/test_real_client.md) | One run with the real LangChain model against a fake server. |
| [tests/test_outlook_drafts.py](tests/test_outlook_drafts.md) | Checks draft saving against a fake server. |
| [tests/test_sync_wiring.py](tests/test_sync_wiring.md) | Checks that the sync gives the mailbox to the pipeline. |
| [migrations/versions/0001_email_tracking.py](migrations/versions/0001_email_tracking.md) | The first database version. |
| [migrations/versions/0002_dispute_records.py](migrations/versions/0002_dispute_records.md) | The second database version. |
