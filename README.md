# Always-on personal assistant for Mac

The local console starts the event workers, recovery loop and delivery worker together. The default `CHAT_MODE=mock` runs the conversation graph with a local name-recall fixture and simulated costs. It makes no OpenAI requests.

**Development build.** The local demo runs in mock mode. Read [verification results](#verification-results) before enabling external integrations.

## Project metrics

**Version 0.1.0 · 28 December 2026** · [Installation](#install-the-python-package) · [Architecture](#how-it-fits-together) · [Test details](#verification-results)

| Component | Count |
|---|---|
| LangGraph workflows | 2 graphs with 3 nodes total. Chat uses `respond` and `review`. Approval uses `approval`. |
| Service commands | 36 distinct commands in [the router](src/assistant/services/commands.py), excluding console and session controls |
| Tool permissions | 9 typed actions across 3 roles. The owner must approve `replace`, `simulate`, `upgrade` and `mcp`. |
| Scheduling | 6 types covering reminders, cron, follow-ups, file watches, digests and weekly reports |
| Runtime guides | 7 packaged skills |
| Database | 12 application tables and 5 Alembic migrations |
| Python source | 76 application files with 6,430 lines and 35 test files with 3,883 lines |
| Total Python | 111 files and 10,313 lines, including comments and blank lines |
| Build and CI | 1 GitHub Actions workflow. The local wheel was about 106 KiB. |

### Local latency

Each row summarizes 30 sequential requests after two warm-ups, for **150 measured requests**. P50 is the median. P95 is the 29th fastest time out of 30. All times are in milliseconds.

| Operation | Mean | P50 | P95 | Max |
|---|---:|---:|---:|---:|
| Mock chat | 28.10 | 27.62 | 30.87 | 32.55 |
| Agent status | 9.99 | 9.94 | 10.84 | 10.85 |
| Recall a saved preference | 10.54 | 10.19 | 12.93 | 13.80 |
| Look up a missing preference | 9.78 | 9.53 | 10.77 | 11.52 |
| Schedule a reminder | 9.92 | 9.98 | 10.35 | 10.45 |

Timing started before event submission and ended after the outbox worker delivered the console reply. The benchmark used a single embedded PostgreSQL connection through PGlite and called the workers directly. It excluded polling delays, Telegram delivery and live OpenAI requests. Reminder timing covers scheduling only. Live response times and concurrent throughput remain unmeasured.

### Test results at a glance

| Check | Local result |
|---|---|
| All collected cases | 427 total across runs. 405 passed, 3 failed and 19 were excluded. |
| Unit tests | 177/177 passed in 0.96 s on 28 December |
| Integration tests | 228/250 passed on 26 December. Three tests timed out waiting for a second database connection. The other 19 require a different test environment. |
| Selected unit cases | 36/36 permission decisions, 24/24 routing examples and 30/30 schedule parsing examples |
| Code quality and packaging | Ruff lint and formatting, mypy and the local package build passed |
| OpenAI test charges | $0 with mock inference |

The selected cases are included in the unit count. See [verification results](#verification-results) for the three failures and outstanding release checks.

### Runtime defaults

| Setting | Default |
|---|---|
| Event workers | 3 concurrent workers, configurable up to 10 |
| Queue polling and lease | Poll every second. A worker holds a 60-second lease. |
| Retry limit | 3 retries |
| Approval expiry | 5 minutes |
| Session reset | After 60 minutes of inactivity |
| OpenAI request timeout | 30 seconds |
| Monthly application spending stop | $19 |
| Memory consolidation | 3 AM in the configured timezone, Asia/Kolkata by default |
| Backup review | Hourly |
| Update checks | Every 6 hours when a release source is configured |

## Install the Python package

Use Python 3.12 or later and Git. In a new working directory run

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install git+https://github.com/jashwanth7ram/always-on-agent.git
always-on-agent --help
```

For an existing checkout, use `python -m pip install .` instead. The package includes database migrations. Supply a running PostgreSQL database and set POSTGRES_HOST, POSTGRES_PORT, POSTGRES_USER, POSTGRES_DB and POSTGRES_PASSWORD in a private `.env` in your working directory. Keep using that directory for each command.

```sh
always-on-agent setup
always-on-agent migrate
always-on-agent --sites
```

Mock chat works without an API key. For paid chat enter your own OpenAI key during setup and select live mode, or set `OPENAI_API_KEY` and `CHAT_MODE=live` locally in `.env`. Never share a populated env file. For Docker, use the checkout instructions below.

## First run

Install uv and start Docker Desktop. On a new checkout only, copy `.env.example` to `.env` and set a unique `POSTGRES_PASSWORD`. Keep the same password for an existing database. From the project root run

```sh
bash scripts/assistant.sh setup
bash scripts/assistant.sh start --sites
```

Leave optional fields blank. Setup generates private site and recovery keys in `secrets/local.env`. Save the recovery key separately. Startup applies migrations, so take a backup before using existing data. For web setup, integrations or recovery see [operations](#operations).

Try one line at a time and wait for each reply.

```text
/remember editor VSCode
/new
/recall editor
/remind 30s Take a break
/write note.txt first draft
/replace note.txt final draft
/pending
```

Review the proposed edit. Type `/approve` followed by the displayed ID within five minutes, or use `/deny` with that ID. Read the result with `/read note.txt`. Files live in a database workspace. Try `/job summary Apples cost 50 rupees`, then `/jobs`. Mock responses are fixtures. Use `/site expenses` and open [your local tracker](http://127.0.0.1:8000/sites/expenses) with the generated site key.

## How it fits together

```mermaid
flowchart TD
    A["Terminal or paired Telegram owner"] --> B["PostgreSQL event queue"]
    C["Timers and private tracker"] --> B
    B --> D["Worker"]
    D --> E["Owner commands and approval checks"]
    D --> F["LangGraph chat and budget checks"]
    E --> G["Workspace and background jobs"]
    F --> H["Saved replies"]
    G --> H
    H --> I["Outbox delivery"]
```

Start reading at `src/assistant/services/commands.py`. It matches explicit commands and a few common phrases. Follow a replacement into `policy.py`, a reminder into `timers.py`, or a delegated task into `jobs.py`. Model output has no authority to approve or run commands. Mock mode disables paid inference. Research, feeds and configured integrations can still use the network.

### Project layout

```mermaid
flowchart TD
    Repo[always-on-agent] --> App[src/assistant]
    Repo --> Scripts[scripts]
    Repo --> Tests[tests]
    App --> Entry[api and channels]
    App --> Work[runtime and graphs]
    App --> Tools[services and skills]
    App --> Data[storage and migrations]
    App --> Config[core, models and budget]
```

### Design diagrams

The next three diagrams show the original design. In the current build, the owner issues tool commands directly. Model replies cannot run tools or grant approval. Approval and recovery steps span several records, so the state diagram describes the overall process.

#### System architecture

```mermaid
flowchart TD
    TG[Telegram] --> IN[(PostgreSQL inbox)]
    CLI[Terminal] --> IN
    SITE[Private sites] --> API[FastAPI]
    API --> IN
    SCH[Scheduler] --> IN
    IN --> W[Worker manager]
    W --> D[Deterministic handlers]
    W --> G[LangGraph workflows]
    G <--> CP[(Graph checkpoints)]
    G <--> MEM[Memory and history]
    G --> B[Budget and model gateway]
    B --> O[OpenAI Responses API]
    G --> P[Tool registry and permission engine]
    P --> A[Approval manager]
    A --> IN
    P --> R[Isolated runner and approved integrations]
    R --> WS[Workspace and artifacts]
    D --> OUT[(Message outbox)]
    G --> OUT
    OUT --> TG
    OUT --> CLI
```

#### Model decisions and approval flow

```mermaid
flowchart TD
    S([Event]) --> C[Load session and relevant context]
    C --> L{Budget and steps available?}
    L -->|Yes| M[Call model]
    L -->|No| F[Finalize or report limit]
    M --> Q{Decision}
    Q -->|Answer| F
    Q -->|Action or delegation| V[Validate tool and scope]
    V --> P{Policy}
    P -->|Allow| T[Execute tool or enqueue job]
    P -->|Ask| I[Checkpoint and interrupt]
    I --> A{Owner decision}
    A -->|Approved| R[Revalidate exact action]
    R -->|Valid| T
    R -->|Changed| D[Return denial or request new approval]
    A -->|Denied or expired| D
    P -->|Deny| D
    T --> U[Record result and check new instructions]
    D --> U
    U --> C
    F --> E([Persist and queue response])
```

#### Event lifecycle and recovery

```mermaid
stateDiagram-v2
    [*] --> Pending
    Pending --> Processing
    Processing --> Completed
    Processing --> WaitingApproval
    WaitingApproval --> Processing
    WaitingApproval --> Rejected
    WaitingApproval --> Expired
    Processing --> RetryScheduled
    RetryScheduled --> Pending
    Processing --> RecoveryRequired
    RecoveryRequired --> Pending
    RecoveryRequired --> Failed
    Processing --> Failed
    Processing --> Cancelled
```

## Run the console without sites

From the project root, with Docker Desktop running and the existing PostgreSQL settings in .env, run

```sh
export UV_PROJECT_ENVIRONMENT="$HOME/venvs/always-on-agent"
docker compose up -d --wait postgres
uv run --locked alembic upgrade head
uv run --locked python -m assistant.cli
```

Use a single terminal for this console demo. Stop any separate FastAPI server or other console using the same database first. They run the same workers, so the reply could otherwise print in a different terminal. Starting the console also processes previously queued work.

```text
You: My name is Jashwanth
Assistant: Got it.
You: What is my name?
Assistant: Your name is Jashwanth.
You: /new
Assistant: Started a new session.
You: /exit
```

Blank lines are ignored. Use /exit, Ctrl+D or Ctrl+C to stop. The first message creates a local owner and console channel if needed. Text and replies are stored in PostgreSQL. Only use this test console with data you intend to store.

## Conversation modes

Use `/status` to check the mode and `/usage` to see the current UTC month's attempts, charges and reservations. `/new` starts a fresh thread without erasing the database. An automatic reset after 60 idle minutes includes up to three previous exchanges. The history limit is 3,000 UTF-8 bytes plus a separate 3,000-byte limit on the current prompt. Long history drops the oldest complete exchanges first.

- `mock` uses a local fixture. Try the conversation above across two terminal runs. Mock usage is kept separate from live usage.
- `echo` keeps the Day 1 console available.
- `live` sends current text and selected live history to OpenAI. It needs `OPENAI_API_KEY` in the local environment and `OPENAI_MODEL=gpt-5.4-mini`. Confirm access and pricing before enabling it. The optional Docker API service defaults to mock mode. The application stores messages and graph checkpoints locally in plaintext.

Use the CLI interactively to add a correction while a reply is pending. Compatible inputs may share a single answer. Wait for a reply between turns when testing recall. The gateway streams internally and the outbox delivers a complete reply.

## What happens to a message

- The terminal commits one event per submitted line. Connection retries reuse its identifier. Typing the same words twice creates two requests.
- A worker claims the event and records an attempt. LangGraph loads the local session and the budget ledger reserves a cost before each request. The worker saves its result and a queued reply together.
- The delivery worker prints the reply and records confirmation. The terminal tracks confirmation for up to 130 seconds. A timeout leaves the saved work available to the workers.
- On restart, an interrupted event becomes eligible for recovery after the lease expires. A saved reply can be delivered without running the handler again. When a print may have happened but confirmation is missing, the system marks delivery UNKNOWN for review. It cannot guarantee exactly-once terminal output across crashes.

## Lint and format

Run these checks from the project root using the same environment as above.

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
```

To apply safe lint fixes and format the project, run both commands below. Review any remaining diagnostics and rerun the checks.

```sh
uv run --locked ruff check --fix .
uv run --locked ruff format .
```

## Verify

```sh
uv run --locked pytest -q
```

The integration suite starts temporary PostgreSQL with Docker. The restart tests kill only their own child workers, then use the same temporary database to verify recovery. Production defaults are longer than the one-second leases used in these tests.

## Local and CI checks

For a new checkout, install uv and Docker, copy `.env.example` to `.env` once and set a unique local PostgreSQL password before starting the development database. The checks below use disposable databases and do not require an application password.

```sh
export UV_PROJECT_ENVIRONMENT="$HOME/venvs/always-on-agent"
bash scripts/check.sh
bash scripts/smoke-compose.sh
```

The first command after export syncs the locked development environment, checks Ruff lint and format, runs strict mypy on application code and migrations, and executes pytest. The second builds an isolated API and PostgreSQL stack, applies migrations, checks for schema drift, verifies both health endpoints, and removes only that temporary stack. The GitHub Actions workflow runs the same scripts on pushes and pull requests and supports manual runs.

### Logs and privacy

The CLI and API write application diagnostics as one JSON record per line to stderr. `LOG_LEVEL` controls verbosity. Set it to `WARNING` for a quieter terminal. Standard output carries user-facing replies. Submitted text, credentials, payloads and raw exception messages are excluded from the application formatter. Only recognized events and selected metadata such as UUIDs, attempt counts and exception classes are emitted. SQL statement echo is disabled. Keep stdout private as it contains replies. This policy does not redact database contents, third-party server logs or external collectors. The application does not create log files by default.

### Optional local FastAPI service

Stop the CLI before starting a separate worker group. For local development with an existing .env, use

```sh
docker compose -f compose.yaml -f compose.api.yaml build api
docker compose -f compose.yaml -f compose.api.yaml run --rm api alembic upgrade head
docker compose -f compose.yaml -f compose.api.yaml up -d --wait api
curl -fsS http://127.0.0.1:8000/ready
docker compose -f compose.yaml -f compose.api.yaml stop api
```

The default Compose file still starts only PostgreSQL. The optional API runs as an unprivileged user with a loopback-only host port. Its build context excludes personal files and credentials.

## Operations

### Start locally

Follow the [first run](#first-run). For a browser form, use `bash scripts/assistant.sh setup --web` and open [local setup](http://127.0.0.1:8765). Stop the wizard after saving. Restart the assistant to reload settings. Blank fields preserve prior values. To disable a saved service remove its settings from both local env files while stopped. Exported environment variables take priority.

Use one worker group per database. The terminal with `--sites` runs a separate loopback site process. Alternatively, after starting PostgreSQL and migrating, use `bash scripts/assistant.sh serve` for the API with workers. Check [readiness](http://127.0.0.1:8000/ready). Only the API provides that readiness route.

For login startup after testing, run `uv run --locked python scripts/mac_service.py install`. Replace `install` with `status` to inspect or `stop` to unload and remove this launch agent. PostgreSQL and Docker need to be available independently. Check `logs/assistant.log` if it restarts. Nothing runs while the Mac sleeps.

### Commands to explore

| Try | What happens |
|---|---|
| `/correct editor Vim`, `/recall editor`, `/forget editor` | Change and remove an explicit preference. |
| `/dream` | Export notes and history locally. History and old backups can retain forgotten text. |
| `/cron 0 9 * * 1-5 Stand up` | Weekday reminder in the owner's timezone. Use numeric five-field cron. Missed repeats coalesce. |
| `/timers`, `/reschedule ID 2h`, `/cancel ID` | Inspect, move a one-time reminder or cancel an active task. Use cron syntax for recurring changes. |
| `/job research Python, PostgreSQL` | Look up public topics on Wikipedia. Never put secrets in search terms. |
| `/jobs`, `/artifact ID`, `/ask ID question` | Check progress, read output or ask a follow-up. Keep at least two workers for concurrent chat. |
| `/site expenses`, `/page notes hello`, `/sites` | Create a tracker or text page and list sites. Try asking for a donut chart inside the tracker. |
| `/simulate friend hello` | Exercise approval without sending a real message. |

### Optional connections

- Keep `CHAT_MODE=mock` for development. Live mode requires a dedicated OpenAI key and the configured priced model. Inspect `/usage`. The default monthly application stop is $19. Check provider spending separately, especially after restoring older data.
- Enter both the Telegram bot token and the owner's numeric private ID in setup. Only pair a bot you control. Test denial from a second account first. Photos and voice are attachments. For PDF extraction build `docker build -f Dockerfile.pdf -t assistant-pdf:local .` and enable the runner.
- For `/check file.py` enable `RUNNER_ENABLED=true` and make the python:3.12-slim Docker image available. This is a syntax check. For MCP configure a trusted loopback HTTP server and comma-separated `MCP_READ_TOOLS`. Verify each tool is read-only before allowing it.
- Sites share one owner key. Keep the service on loopback. No Tailscale access has been provisioned. Never expose the setup wizard or API publicly.

### Backup and restore

Keep `BACKUP_KEY` outside this machine in a password manager. Database contents, Markdown exports and chat output are private plaintext. Only encrypted snapshots belong in backup storage.

1. Run `/commit` and inspect the job result. Check `workspace/backups/workspace.enc` and `history.enc`. For optional remote copies configure a GitHub App restricted to two distinct private repositories with contents read/write, its installation ID, local private key path and both repository names. Set `BACKUP_ENABLED=true` only after checking access.
2. For a full local database snapshot run `bash scripts/assistant.sh setup --dump`. Keep a separate copy of `database.enc`. Install matching PostgreSQL client tools first. This file is separate from both GitHub backups.
3. Rehearse in a disposable environment with workers stopped, integrations off, the original key and copied encrypted files. Use one recovery method below. Never restore over the original database.

**Workspace recovery.** Migrate an empty database, run the console once with `/status`, then exit. Run `bash scripts/assistant.sh setup --restore workspace`. The assistant rebuilds notes and pauses recurring schedules. One-time timers and approvals are excluded. Independently use `bash scripts/assistant.sh setup --restore history` to export readable Markdown under `workspace/recovered-history`. Append `--github` to either command to fetch its remote copy.

**Database recovery.** Use `bash scripts/assistant.sh setup --restore-db restore_trial` with a role allowed to create a new database. Only switch the test configuration to that database after successful reconciliation. Pending effects are quarantined, running jobs cancelled and held costs marked uncertain. Review delivery records and provider billing before any retry. Inspect `/timers` and use `/resume ID` for wanted recurring schedules. Recreate one-time reminders manually after review.

### Updates and troubleshooting

For the optional Compose API with default image tags and port 8000, configure a trusted public `UPDATE_REPO`. Review the offered commit and release notes before using `/upgrade version` and approving it. Back up first. Stop any host workers. Run `PYTHONPATH=src uv run --locked python scripts/update.py` from the project root. This changes the API image only. It does not update the checkout or migrate schemas. For compatible schemas use `--rollback` to restore the previous image. Inspect `workspace/updates/result.txt` and readiness. This flow still needs a real Docker rehearsal.

- If PostgreSQL fails, check Docker Desktop, `docker compose ps`, the configured port and the original password. Changing a password in a file does not change an existing database role.
- If a reply disappears, check for another worker group and inspect the inbox before resending. UNKNOWN delivery may have succeeded.
- If the tracker rejects a save, reload the latest revision and reapply the edit. For a rejected login verify the site key and restart after changing it.

## Verification results

Local test snapshot from 26 December 2026.

**Release blocked.** Working tree based on e10f797, Alembic head f21aa641c31b. No release tag, production migration, login installation or paid call was made.

| Run | Result | Elapsed |
|---|---|---:|
| Unit suite, final | 177 passed | 1.14 s |
| Integration suite on the temporary embedded adapter | 228 passed, 3 failed, 19 deselected | 157.69 s |
| Focused service rerun after recovery changes | 22 passed, included in the integration count | 15.80 s |

The 427 collected cases include parameterized examples. Across these runs 405 passed. The runs used mock inference and cost $0 in OpenAI charges. Times measure test runs. End-to-end live latency, monthly spend and idle provider traffic were not measured.

### Test environment and failures

The Docker socket and local database connections were unavailable. A temporary test adapter ran PostgreSQL 17.5 via PGlite over pipes with one connection, adapted checkpoint access and regular index creation. Approval replay used in-memory checkpoint fixtures. This adapter is separate from the project and cannot validate normal multi-process locking or the production checkpoint driver.

Both variants of `test_failure_transaction_visibility` and `test_claim_and_create_invisible_before_commit` timed out waiting for a second connection. The 19 excluded cases cover environment-dependent connectivity, subprocess and concurrency paths. Keep these checks open until they run with real PostgreSQL. No production timeout or transaction semantics were relaxed.

### What passed locally

- The service unit suite includes 36 role decisions, 24 routing examples, 30 time and cron examples, invalid paths, pairing, interruption, delivery failures and simulated image rollback. These measure fixed inputs. They do not estimate open-ended model accuracy.
- Service integration cases cover correction and forgetting, repeated and failed exports, missed timers, duplicate approval, cancellation during another conversation, conflicting site edits, backup failures and restore reconciliation. A separate local API exercise checked missing credentials, expense persistence, chart edits and queueing a site question.
- An encrypted workspace restored into an empty owner with recurring timers paused. Corrupt ciphertext and a second restore over populated data were rejected. The image rollback test simulated an unavailable candidate and a healthy prior version.

### Remaining release checks

Run from the project root with uv. The first command needs no running services once dependencies are available. The others need Docker Desktop.

```sh
bash scripts/evaluate.sh --offline
bash scripts/check.sh
bash scripts/smoke-compose.sh
bash scripts/evaluate.sh
```

Review the JUnit files under `data/evaluations`. Rehearse a clean install, interrupted approval across a process restart, concurrent workers, sleep and wake, site restart, runner isolation, PDF parsing, MCP access and database restore on disposable infrastructure. Verify a real rollback with compatible images before enabling updates.

Separately test a paired Telegram bot, the dedicated OpenAI project within the remaining budget, GitHub App backups and optional private networking. Check billing, logs and duplicate deliveries. Replay the [first run](#first-run) before tagging a release.

### Scope

The assistant routes a defined set of commands and phrases. It offers a tracker and plain text pages, checks Python syntax, stores media attachments and simulates outgoing actions. General autonomous tool selection, arbitrary application generation, voice transcription, automatic private-network setup and unrestricted shell execution are outside this build. Never assume a forgotten preference disappears from archived chat or snapshots.
