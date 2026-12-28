# Local verification · 26 December 2026

**Release blocked.** Working tree based on e10f797, Alembic head f21aa641c31b. No release tag, production migration, login installation or paid call was made.

| Run | Result | Elapsed |
|---|---|---:|
| Unit suite, final | 177 passed | 1.14 s |
| Integration suite on the temporary embedded adapter | 228 passed, 3 failed, 19 deselected | 157.69 s |
| Focused service rerun after recovery changes | 22 passed, included in the integration count | 15.80 s |

The 427 collected cases include parameterized examples. Across these runs 405 passed. The runs used mock inference and cost $0 in OpenAI charges. Times measure test runs. End-to-end live latency, monthly spend and idle provider traffic were not measured.

## Test environment and failures

The Docker socket and local database connections were unavailable. A temporary test adapter ran PostgreSQL 17.5 via PGlite over pipes with one connection, adapted checkpoint access and regular index creation. Approval replay used in-memory checkpoint fixtures. This adapter is separate from the project and cannot validate normal multi-process locking or the production checkpoint driver.

Both variants of `test_failure_transaction_visibility` and `test_claim_and_create_invisible_before_commit` timed out waiting for a second connection. The 19 excluded cases cover environment-dependent connectivity, subprocess and concurrency paths. Keep these checks open until they run with real PostgreSQL. No production timeout or transaction semantics were relaxed.

## What passed locally

- The service unit suite includes 36 role decisions, 24 routing examples, 30 time and cron examples, invalid paths, pairing, interruption, delivery failures and simulated image rollback. These measure fixed inputs. They do not estimate open-ended model accuracy.
- Service integration cases cover correction and forgetting, repeated and failed exports, missed timers, duplicate approval, cancellation during another conversation, conflicting site edits, backup failures and restore reconciliation. A separate local API exercise checked missing credentials, expense persistence, chart edits and queueing a site question.
- An encrypted workspace restored into an empty owner with recurring timers paused. Corrupt ciphertext and a second restore over populated data were rejected. The image rollback test simulated an unavailable candidate and a healthy prior version.

## Remaining release checks

Run from the project root with uv. The first command needs no running services once dependencies are available. The others need Docker Desktop.

```sh
bash scripts/evaluate.sh --offline
bash scripts/check.sh
bash scripts/smoke-compose.sh
bash scripts/evaluate.sh
```

Review the JUnit files under `data/evaluations`. Rehearse a clean install, interrupted approval across a process restart, concurrent workers, sleep and wake, site restart, runner isolation, PDF parsing, MCP access and database restore on disposable infrastructure. Verify a real rollback with compatible images before enabling updates.

Separately test a paired Telegram bot, the dedicated OpenAI project within the remaining budget, GitHub App backups and optional private networking. Check billing, logs and duplicate deliveries. Replay the [sprint demo](../SEVEN-DAY-PLAN.md) before tagging a release.

## Scope

The assistant routes a defined set of commands and phrases. It offers a tracker and plain text pages, checks Python syntax, stores media attachments and simulates outgoing actions. General autonomous tool selection, arbitrary application generation, voice transcription, automatic private-network setup and unrestricted shell execution are outside this build. Never assume a forgotten preference disappears from archived chat or snapshots.
