# Diagrams, one per Python file

Start with the [end-to-end workflow](../WORKFLOW.md).

| File | What it does |
| --- | --- |
| [dispute/__init__.py](dispute/__init__.md) | The package marker. It holds no logic; it lets the other files be imported as `dispute.*`. |
| [dispute/agents/__init__.py](dispute/agents/__init__.md) | The package marker for the three agents. |
| [dispute/agents/supervisor.py](dispute/agents/supervisor.md) | Decides which agents handle an email thread. |
| [dispute/agents/reply.py](dispute/agents/reply.md) | Writes a draft answer. Nothing here sends email. |
| [dispute/agents/extraction.py](dispute/agents/extraction.md) | Simple path first; the model-driven loop only for hard cases. |
| [dispute/api.py](dispute/api.md) | The web routes and the pipeline that connects the agents. |
| [dispute/config.py](dispute/config.md) | Reads the environment into typed settings objects. |
| [dispute/db.py](dispute/db.md) | Creates the database connection. |
| [dispute/extract.py](dispute/extract.md) | Turns text into records, splitting long threads. |
| [dispute/llm.py](dispute/llm.md) | The only file that talks to the AI model. |
| [dispute/models.py](dispute/models.md) | The shapes of the data that moves through the system. |
| [dispute/ocr.py](dispute/ocr.md) | Gets text out of PDFs. |
| [dispute/outlook.py](dispute/outlook.md) | Reads mail and saves drafts through Microsoft Graph. |
| [dispute/security.py](dispute/security.md) | Checks everything sent to the AI model. |
| [dispute/storage.py](dispute/storage.md) | Stores files and notes them in the database. |
| [dispute/sync.py](dispute/sync.md) | The scheduled run, step by step. |
| [dispute/tables.py](dispute/tables.md) | The database tables and how they link. |
| [dispute/tenant.py](dispute/tenant.md) | The client rules applied to every extracted record. |
| [dispute/toolkit.py](dispute/toolkit.md) | Pure helpers that clean values. No network, no database. |
| [dispute/tools.py](dispute/tools.md) | The two tools the extraction agent can call. |
| [migrations/env.py](migrations/env.md) | How Alembic connects and applies changes. |
| [migrations/versions/0001_email_tracking.py](migrations/versions/0001_email_tracking.md) | The first database version. |
| [migrations/versions/0002_dispute_records.py](migrations/versions/0002_dispute_records.md) | The second database version. |
| [tests/conftest.py](tests/conftest.md) | Shared fake objects for the tests. |
| [tests/test_security.py](tests/test_security.md) | Checks the security gate. |
| [tests/test_routing.py](tests/test_routing.md) | Checks every supervisor route. |
| [tests/test_outlook_drafts.py](tests/test_outlook_drafts.md) | Checks draft saving against a fake server. |
| [tests/test_sync_wiring.py](tests/test_sync_wiring.md) | Checks that the sync gives the mailbox to the pipeline. |
| [tests/test_tenant_rules.py](tests/test_tenant_rules.md) | Checks the Acme rules. |
