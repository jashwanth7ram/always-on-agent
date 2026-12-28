# Day 1 verification

## Reproduce the checks

Use the [local commands](../README.md#step-9--local-and-ci-checks). Run with Docker available. No external model or messaging credentials are required.

| Check | Verified locally |
| --- | --- |
| Fresh uv environment with no .env | Locked install, Ruff, strict mypy and 216 tests passed |
| Clean Compose project | New PostgreSQL volume, migration to head, no Alembic drift, successful health and readiness checks, graceful shutdown |
| Restart after claiming | Failed attempt retained, one completed retry, one visible reply |
| Restart after saving | Saved reply delivered once without rerunning the handler |
| Restart after printing | Delivery marked UNKNOWN and no duplicate print |
| Idle runtime | Only the temporary database connection observed in the idle test |
| Diagnostics | JSON output checked for fake credentials, exception text and user messages |
| GitHub Actions | Workflow checked with actionlint and scripts run locally. Hosted execution pending a remote and a push |

These checks exercise the local echo handler. The database is disposable in tests. The smoke test uses a random Compose project, port numbers, credentials and volume, so it never needs to reset the development database.

## Boundaries for later services

| Component | Allowed inputs and storage | Isolation |
| --- | --- | --- |
| API and background workers | Project package, application settings and PostgreSQL | Loopback host port. No Docker socket or personal directory mounts |
| Future tool runner | Approved workspace files and per-job scratch data | Separate non-root container. No app password, home directory, Docker socket or default network access |
| Future private site | Published output only | Separate loopback service with read-only content. No shared credentials or writable application storage |
| Future restore checks | Selected backup and a fresh, temporary database | Separate project, temporary credentials, no live volumes or outbound delivery. Verify schema and record counts before any cutover |

Keep secrets, local environments, caches, application logs, scratch files and raw database volumes out of source and workspace backups. Use a dedicated encrypted database export for persistent records. The Docker build context is allowlisted separately. The clean install test validates an empty database. It does not prove that an encrypted backup can be restored.

## Remaining external work

The hosted pipeline, live OpenAI, Telegram and private backup integrations remain unverified. The runner, private site and backup services are later deliverables. The current test console stores plaintext inputs and replies in local PostgreSQL. Keep tests to non-sensitive examples until a retention policy is configured.
