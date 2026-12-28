# Day 2 verification

December 26, 2026 · Working tree based on `e10f797` · Alembic head `d247ac6029af`

The mock terminal demo passed. No paid requests were sent. Actual API spend was $0. The model prices used in the ledger match the [GPT-5.4 mini model page](https://developers.openai.com/api/docs/models/gpt-5.4-mini) checked today. Access on the owner's API project remains unverified.

## What ran

| Check | Outcome |
| --- | --- |
| Ruff, formatting, strict mypy and locked dependencies | Passed |
| Unit suite | 48 passed, including mocked HTTP responses, disabled tool calls, replay, steering limits and deadlines |
| Selected integration tests | 38 passed using an embedded PostgreSQL 17.5 test adapter, including schema consistency, worker routing, budgets, sessions and recovery |
| CLI restart | Two Python processes used the same temporary database. The second recalled Jashwanth. After /new, it reported no known name. /usage showed three attempts and zero reserved funds. |
| Idle expiry | A simulated 61-minute gap created a new session and preserved recent context. A fourth-oldest exchange was excluded in a separate test. |
| Spending stop | With the test stop set to zero, the model request spy recorded no calls. /usage still worked. |
| Competing reservations | Two tasks requested $0.02 against a $0.03 cap. Only one succeeded. The embedded adapter serialized access to one database connection. Independent row-lock contention remains unverified. |

Docker and direct development database connections were denied in this environment. A temporary test harness ran Alembic's SQL on PGlite through local pipes. The harness adapted LangGraph's PostgreSQL cursor to asyncpg and built the checkpoint indexes without CONCURRENTLY. The project still uses the standard psycopg saver and Docker PostgreSQL. The harness was external to the working tree. The CLI restart demo ran separately from pytest. The full 276-test suite was collected only.

## Read the code in this order

1. `src/assistant/budget/ledger.py` calculates token costs, locks the month, reserves, and reconciles. A timeout keeps the estimate reserved.
2. `src/assistant/graphs/main.py` runs the model and checks for corrections. Saved state lets a retry resume after an interrupted review.
3. `src/assistant/runtime/sessions.py` selects history, batches input and handles idle expiry and resets.
4. `src/assistant/runtime/chat.py` connects the graph, ledger and gateway. The worker commits the visible exchange and outbox reply together.

## Remaining checks

With Docker available, run `bash scripts/check.sh` and `bash scripts/smoke-compose.sh` for the standard test environment. The development database still needs `uv run --locked alembic upgrade head`. The new migration creates the agent_graph schema. LangGraph sets up its own tables on first use. Downgrade deliberately fails if that schema still contains checkpoints. No development data was changed.

Keep mock mode until the dedicated project has verified access. The terminal delivers final answers through the outbox. It does not execute tools. The 90-second task deadline, five-attempt cap and $0.03 task limit apply to simple chat. Other task profiles and real tool permissions belong to later phases.
