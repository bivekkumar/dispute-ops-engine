# Database migrations (Alembic)

Alembic manages one schema, `dispute`: the scheduler's tracking tables, the kept
dispute records and Alembic's own version table. Other schemas are never touched.

## Rules

1. Every change to the `dispute` schema is a revision file in `versions/`.
2. Develop and test against local Postgres (`docker-compose.dev.yml`).
3. For production, generate the SQL, review it, back up the database, then apply it
   with a dedicated migration role rather than the application role.
4. Every revision has a working `downgrade()`.

## Commands

Run from the repo root with `DATABASE_URL` set:

```bash
alembic upgrade head
alembic downgrade -1
alembic current
alembic revision --rev-id 0003 -m "describe the change"
```

SQL for review, without connecting to a database:

```bash
alembic upgrade head --sql > dispute_schema_upgrade.sql
```
